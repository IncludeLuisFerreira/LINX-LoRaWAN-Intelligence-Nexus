"""Métricas EMF do consumer de telemetria (sem PII/cardinalidade)."""

from __future__ import annotations

import io
import json

from linx_shared.observability.emf import EmfEmitter

from telemetry_consumer.config import ConsumerSettings
from telemetry_consumer.consumer import RabbitConsumer


class FakeMessage:
    def __init__(self, body: bytes):
        self.body = body
        self.acked = False

    def ack(self):
        self.acked = True


class FakeChannel:
    def __init__(self):
        self.published = []

    def basic_publish(self, body, exchange, routing_key):
        self.published.append((body, exchange, routing_key))


VALID_ENVELOPE = {
    "app_id": "app-1",
    "dev_eui": "aabbccddeeff",
    "event_type": "up",
    "payload": {"temperature": 21.5},
    "timestamp": "2026-10-08T12:00:00Z",
}


def _metrics(stream: io.StringIO) -> list[dict]:
    return [
        json.loads(line)
        for line in stream.getvalue().splitlines()
        if line.strip()
    ]


def _assert_schema(records: list[dict]) -> None:
    for record in records:
        assert record["Service"] == "telemetry-consumer"
        assert record["AppId"] == "app-1"
        names = {
            dim
            for directive in record["_aws"]["CloudWatchMetrics"]
            for dim in directive["Dimensions"]
        }
        assert names <= {"Service", "TenantId", "AppId"}
        serialized = json.dumps(record)
        assert "aabbccddeeff" not in serialized
        assert "dev_eui" not in serialized
        assert "payload" not in serialized
        assert "message" not in serialized


async def _ok(envelope):
    return True


def test_consumo_bem_sucedido_emite_contador_e_latencia():
    stream = io.StringIO()
    emitter = EmfEmitter("telemetry-consumer", app_id="app-1", stream=stream)
    consumer = RabbitConsumer(
        ConsumerSettings(app_id="app-1"),
        None,
        _ok,
        channel=FakeChannel(),
        emitter=emitter,
    )
    message = FakeMessage(json.dumps(VALID_ENVELOPE).encode())
    consumer._handle_message(message)
    assert message.acked is True

    records = _metrics(stream)
    names = {
        metric["Name"]
        for record in records
        for directive in record["_aws"]["CloudWatchMetrics"]
        for metric in directive["Metrics"]
    }
    assert {"IngestProcessed", "IngestLatency"} <= names
    _assert_schema(records)
    latency = [
        record["IngestLatency"]
        for record in records
        if "IngestLatency" in record
    ]
    assert latency and latency[0] >= 0


def test_payload_invalido_e_dlq_emitem_metricas():
    stream = io.StringIO()
    emitter = EmfEmitter("telemetry-consumer", app_id="app-1", stream=stream)
    channel = FakeChannel()
    consumer = RabbitConsumer(
        ConsumerSettings(app_id="app-1"),
        None,
        _ok,
        channel=channel,
        emitter=emitter,
    )
    consumer._handle_message(FakeMessage(b"not-json"))

    records = _metrics(stream)
    names = {
        metric["Name"]
        for record in records
        for directive in record["_aws"]["CloudWatchMetrics"]
        for metric in directive["Metrics"]
    }
    assert {"IngestRejected", "IngestFailed", "IngestDeadLettered"} <= names
    _assert_schema(records)
    assert channel.published[0][2] == "linx.telemetry.app-1.dlq"


def test_retry_exaustivo_conta_falha_e_retries():
    stream = io.StringIO()
    emitter = EmfEmitter("telemetry-consumer", app_id="app-1", stream=stream)

    async def _fail(envelope):
        raise RuntimeError("db down")

    consumer = RabbitConsumer(
        ConsumerSettings(
            app_id="app-1",
            consumer_max_retries=1,
            consumer_retry_backoff_seconds=0.0,
        ),
        None,
        _fail,
        channel=FakeChannel(),
        emitter=emitter,
    )
    consumer._handle_message(FakeMessage(json.dumps(VALID_ENVELOPE).encode()))
    records = _metrics(stream)
    names = {
        metric["Name"]
        for record in records
        for directive in record["_aws"]["CloudWatchMetrics"]
        for metric in directive["Metrics"]
    }
    assert {
        "IngestRetries",
        "IngestFailed",
        "IngestDeadLettered",
    } <= names
    _assert_schema(records)
