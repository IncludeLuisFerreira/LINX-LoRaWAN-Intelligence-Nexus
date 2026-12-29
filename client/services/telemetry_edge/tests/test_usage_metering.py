"""Testes do callback de uso de webhooks do telemetry_edge (#457)."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

import httpx
from linx_shared.models.webhook_endpoint import WebhookEndpoint

from telemetry_edge.usage import (
    HttpUsageReporter,
    delivery_usage_event_id,
)
from telemetry_edge.webhook_delivery import (
    DeliveryRecord,
    WebhookDeliveryService,
)

NOW = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)


class InMemoryDeliveryRepository:
    def __init__(self) -> None:
        self._records: dict[tuple[uuid.UUID, uuid.UUID], DeliveryRecord] = {}

    async def find(
        self, webhook_id: uuid.UUID, event_id: uuid.UUID
    ) -> DeliveryRecord | None:
        return self._records.get((webhook_id, event_id))

    async def save(self, record: DeliveryRecord) -> DeliveryRecord:
        if record.id is None:
            record.id = len(self._records) + 1
        self._records[(record.webhook_id, record.event_id)] = record
        return record


class FakeReporter:
    def __init__(self) -> None:
        self.calls: list[tuple[uuid.UUID, uuid.UUID, uuid.UUID]] = []

    async def report_delivery_created(
        self,
        *,
        application_id,
        webhook_id,
        event_id,
    ) -> None:
        self.calls.append(
            (uuid.UUID(str(application_id)), webhook_id, event_id)
        )

    async def close(self) -> None:
        return None


def _endpoint() -> WebhookEndpoint:
    return WebhookEndpoint(
        id=uuid.uuid4(),
        application_id=uuid.uuid4(),
        url="https://example.test/hook",
        secret=b"secret",
        events=["up"],
        enabled=True,
    )


async def test_retry_does_not_report_usage_again():
    endpoint = _endpoint()
    event_id = uuid.uuid4()
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(503, request=request)
        return httpx.Response(200, request=request)

    reporter = FakeReporter()
    repository = InMemoryDeliveryRepository()
    service = WebhookDeliveryService(
        repository,
        transport=httpx.MockTransport(handler),
        now_factory=lambda: NOW,
        usage_reporter=reporter,
    )
    try:
        first = await service.deliver(
            endpoint, event_id, "up", {"event_type": "up"}
        )
        assert first.status == "failed"
        assert len(reporter.calls) == 1
        retry = await service.deliver(
            endpoint,
            event_id,
            "up",
            {"event_type": "up"},
            now=NOW.replace(second=10),
        )
        assert retry.status == "success"
        assert retry.attempts == 2
        assert len(reporter.calls) == 1
        assert reporter.calls[0][0] == endpoint.application_id
    finally:
        await service.close()


async def test_http_usage_reporter_stable_event_id_and_headers():
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(202, json={"accepted": True})

    class Settings:
        control_api_url = "http://control.test"
        app_service_token = "edge-token"

    app_id = uuid.uuid4()
    webhook_id = uuid.uuid4()
    event_id = uuid.uuid4()
    async_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    reporter = HttpUsageReporter(Settings(), client=async_client)
    await reporter.report_delivery_created(
        application_id=app_id,
        webhook_id=webhook_id,
        event_id=event_id,
    )
    await async_client.aclose()
    assert len(captured) == 1
    request = captured[0]
    assert request.url.path == (
        f"/internal/v1/applications/{app_id}/usage-events"
    )
    assert request.headers["X-Edge-Service-Token"] == "edge-token"
    assert request.headers["X-Linx-App-Id"] == str(app_id)
    import json

    body = json.loads(request.content)
    assert body["metric"] == "webhook_deliveries"
    assert body["delta"] == 1
    assert body["event_id"] == delivery_usage_event_id(
        app_id, webhook_id, event_id
    )
