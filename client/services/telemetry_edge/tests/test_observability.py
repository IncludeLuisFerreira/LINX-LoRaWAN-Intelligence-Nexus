"""Métricas EMF do edge: fan-out, stream e webhooks (sem PII)."""

from __future__ import annotations

import asyncio
import io
import json
from dataclasses import replace
from datetime import datetime, timezone
from uuid import UUID, uuid4

import httpx
from linx_shared.models.webhook_endpoint import WebhookEndpoint
from linx_shared.observability.emf import EmfEmitter

from telemetry_edge.config import ConsumerSettings
from telemetry_edge.consumer import TelemetryConsumer
from telemetry_edge.fanout import Fanout
from telemetry_edge.models import TelemetryItem
from telemetry_edge.webhook_delivery import (
    DeliveryRecord,
    WebhookDeliveryService,
)


def _records(stream: io.StringIO) -> list[dict]:
    return [
        json.loads(line)
        for line in stream.getvalue().splitlines()
        if line.strip()
    ]


def _metric_names(records: list[dict]) -> set[str]:
    return {
        metric["Name"]
        for record in records
        for directive in record["_aws"]["CloudWatchMetrics"]
        for metric in directive["Metrics"]
    }


def _assert_schema(records: list[dict], service: str = "telemetry-edge"):
    for record in records:
        assert record["Service"] == service
        dims = {
            dim
            for directive in record["_aws"]["CloudWatchMetrics"]
            for dim in directive["Dimensions"]
        }
        assert dims <= {"Service", "TenantId", "AppId"}
        serialized = json.dumps(record)
        assert "dev_eui" not in serialized
        assert "aabbcc" not in serialized
        assert "https://" not in serialized
        assert "webhook_id" not in serialized


class FakeRedis:
    def __init__(self):
        self.streams = []
        self.lists = []

    async def xadd(self, key, fields, maxlen=None, approximate=None):
        self.streams.append((key, fields))
        return "1700000000000-0"

    async def rpush(self, key, value):
        self.lists.append((key, value))


class InMemoryRepository:
    def __init__(self):
        self._records: dict[tuple[UUID, UUID], DeliveryRecord] = {}

    async def find(self, webhook_id, event_id):
        return self._records.get((webhook_id, event_id))

    async def save(self, record):
        if record.id is None:
            record = replace(record, id=len(self._records) + 1)
        self._records[(record.webhook_id, record.event_id)] = record
        return record


def _endpoint() -> WebhookEndpoint:
    return WebhookEndpoint(
        id=uuid4(),
        application_id=uuid4(),
        url="https://example.test/hook",
        secret=b"super-secret",
        events=["up"],
        enabled=True,
    )


def _item() -> TelemetryItem:
    return TelemetryItem(
        dev_eui="aabbcc",
        event_type="up",
        payload={"temperature": 20},
        timestamp=datetime(2026, 12, 12, 10, tzinfo=timezone.utc),
    )


def test_fanout_publish_emite_stream_e_latencia():
    stream = io.StringIO()
    emitter = EmfEmitter("telemetry-edge", app_id="app-a", stream=stream)
    fanout = Fanout(
        "redis://localhost:6379/0",
        client=FakeRedis(),
        app_id="app-a",
        emitter=emitter,
    )
    asyncio.run(fanout.publish("app-a", _item()))
    records = _records(stream)
    assert {"StreamPublished", "EdgeLatency"} <= _metric_names(records)
    _assert_schema(records)


def test_fanout_erro_emite_contador():
    stream = io.StringIO()
    emitter = EmfEmitter("telemetry-edge", app_id="app-a", stream=stream)

    class BrokenRedis(FakeRedis):
        async def xadd(self, *args, **kwargs):
            raise RuntimeError("redis down")

    fanout = Fanout(
        "redis://localhost:6379/0",
        client=BrokenRedis(),
        app_id="app-a",
        emitter=emitter,
    )
    try:
        asyncio.run(fanout.publish("app-a", _item()))
    except RuntimeError:
        pass
    records = _records(stream)
    assert "EdgeFanoutErrors" in _metric_names(records)
    _assert_schema(records)


def test_webhook_sucesso_e_falha_emitem_metricas():
    endpoint = _endpoint()
    event_id = uuid4()
    stream = io.StringIO()
    emitter = EmfEmitter("telemetry-edge", stream=stream)

    def ok(request: httpx.Request) -> httpx.Response:
        return httpx.Response(204, request=request)

    service = WebhookDeliveryService(
        InMemoryRepository(),
        transport=httpx.MockTransport(ok),
        emitter=emitter,
    )

    async def deliver_ok():
        try:
            await service.deliver(
                endpoint, event_id, "up", {"dev_eui": "aabbcc"}
            )
        finally:
            await service.close()

    asyncio.run(deliver_ok())
    records = _records(stream)
    assert {"WebhookDelivered", "WebhookLatency"} <= _metric_names(records)
    _assert_schema(records)

    stream2 = io.StringIO()
    emitter2 = EmfEmitter("telemetry-edge", stream=stream2)
    service2 = WebhookDeliveryService(
        InMemoryRepository(),
        transport=httpx.MockTransport(
            lambda request: httpx.Response(500, request=request)
        ),
        max_attempts=1,
        emitter=emitter2,
    )

    async def deliver_fail():
        try:
            await service2.deliver(
                endpoint, event_id, "up", {"dev_eui": "aabbcc"}
            )
        finally:
            await service2.close()

    asyncio.run(deliver_fail())
    records2 = _records(stream2)
    assert {
        "WebhookFailed",
        "WebhookDeadLettered",
        "WebhookLatency",
    } <= _metric_names(records2)
    _assert_schema(records2)


def test_edge_consumer_rejeita_e_conta_cross_tenant():
    stream = io.StringIO()
    emitter = EmfEmitter("telemetry-edge", app_id="app-a", stream=stream)

    class FakeAmqp:
        @staticmethod
        def Connection(url):
            return None

    consumer = TelemetryConsumer(
        ConsumerSettings(
            app_id="app-a",
            rabbit_url="amqp://tenant:pass@localhost:5672/%2f",
        ),
        handler=None,
        amqp=FakeAmqp,
        emitter=emitter,
    )

    class Delivery:
        def __init__(self, routing_key, body):
            self._method = type("M", (), {"routing_key": routing_key})()
            self.body = body
            self.acked = False
            self.nacked = False

        def ack(self):
            self.acked = True

        def nack(self, requeue=False):
            self.nacked = True

    invalid = Delivery("application.app-a.device.aabbcc.up", b"not-json")
    consumer._handle_delivery(invalid)
    assert invalid.acked

    cross = Delivery(
        "application.app-b.device.aabbcc.up",
        json.dumps(
            {
                "app_id": "app-b",
                "payload": {},
                "timestamp": "2026-12-12T10:00:00Z",
            }
        ).encode(),
    )
    consumer._handle_delivery(cross)
    assert cross.acked

    records = _records(stream)
    assert {
        "EdgeRejected",
        "EdgeCrossTenantDropped",
    } <= _metric_names(records)
    _assert_schema(records)
