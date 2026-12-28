"""Testes da entrega de webhooks com assinatura e retry (H1)."""

from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import httpx
from linx_shared.models.webhook_endpoint import WebhookEndpoint

from telemetry_edge.webhook_delivery import (
    BACKOFF_SCHEDULE,
    MAX_ATTEMPTS,
    DeliveryRecord,
    WebhookDeliveryService,
    sign_payload,
)


class InMemoryDeliveryRepository:
    """Repositório em memória para isolar os testes do Postgres."""

    def __init__(self) -> None:
        self._records: dict[tuple[UUID, UUID], DeliveryRecord] = {}

    async def find(
        self, webhook_id: UUID, event_id: UUID
    ) -> DeliveryRecord | None:
        return self._records.get((webhook_id, event_id))

    async def save(self, record: DeliveryRecord) -> DeliveryRecord:
        if record.id is None:
            record = replace(record, id=len(self._records) + 1)
        self._records[(record.webhook_id, record.event_id)] = record
        return record

    async def all(self) -> list[DeliveryRecord]:
        return list(self._records.values())


def _endpoint(
    *, secret: bytes = b"super-secret", events=None
) -> WebhookEndpoint:
    return WebhookEndpoint(
        id=uuid4(),
        application_id=uuid4(),
        url="https://example.test/hook",
        secret=secret,
        events=events or ["up"],
        enabled=True,
    )


def _ok_response(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"received": True}, request=request)


def _signature_secret(request: httpx.Request, secret: bytes) -> str:
    header = request.headers["X-Linx-Signature"]
    parts = dict(part.split("=", 1) for part in header.split(","))
    timestamp = parts["t"]
    expected = hmac.new(
        secret,
        f"{timestamp}.".encode() + request.content,
        hashlib.sha256,
    ).hexdigest()
    assert parts["v1"] == expected
    return timestamp


async def test_signature_header_valid():
    endpoint = _endpoint()
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(204, request=request)

    service = WebhookDeliveryService(
        InMemoryDeliveryRepository(),
        transport=httpx.MockTransport(handler),
    )
    try:
        await service.deliver(
            endpoint,
            uuid4(),
            "up",
            {"dev_eui": "aabbcc", "payload": {"temperature": 21}},
        )
    finally:
        await service.close()

    assert len(seen) == 1
    request = seen[0]
    timestamp = _signature_secret(request, endpoint.secret)
    assert int(timestamp) > 0
    assert request.headers["X-Linx-Event"] == "up"
    assert UUID(request.headers["X-Linx-Event-Id"])
    assert UUID(request.headers["X-Linx-Delivery"])
    assert json.loads(request.content)["dev_eui"] == "aabbcc"


async def test_success_marks_done():
    endpoint = _endpoint()
    event_id = uuid4()
    repository = InMemoryDeliveryRepository()
    service = WebhookDeliveryService(
        repository, transport=httpx.MockTransport(_ok_response)
    )
    now = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)
    try:
        record = await service.deliver(
            endpoint, event_id, "up", {"dev_eui": "aabbcc"}, now=now
        )
    finally:
        await service.close()

    assert record.status == "success"
    assert record.attempts == 1
    assert record.last_status_code == 200
    assert record.completed_at == now
    assert record.next_attempt_at is None
    stored = await repository.find(endpoint.id, event_id)
    assert stored is not None
    assert stored.status == "success"


async def test_failure_retries_with_backoff():
    endpoint = _endpoint()
    event_id = uuid4()
    repository = InMemoryDeliveryRepository()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, request=request)

    service = WebhookDeliveryService(
        repository, transport=httpx.MockTransport(handler)
    )
    now = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)
    try:
        record = await service.deliver(
            endpoint, event_id, "up", {"dev_eui": "aabbcc"}, now=now
        )
    finally:
        await service.close()

    assert record.status == "failed"
    assert record.attempts == 1
    assert record.last_status_code == 503
    assert record.completed_at is None
    assert record.next_attempt_at == now + timedelta(
        seconds=BACKOFF_SCHEDULE[0]
    )
    assert record.last_error is not None


async def test_dead_after_max_attempts():
    endpoint = _endpoint()
    event_id = uuid4()
    repository = InMemoryDeliveryRepository()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, request=request)

    service = WebhookDeliveryService(
        repository, transport=httpx.MockTransport(handler)
    )
    now = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)
    record: DeliveryRecord | None = None
    try:
        for attempt in range(MAX_ATTEMPTS):
            record = await service.deliver(
                endpoint,
                event_id,
                "up",
                {"dev_eui": "aabbcc"},
                now=now,
            )
            assert record is not None
            if attempt < MAX_ATTEMPTS - 1:
                assert record.status == "failed"
                assert record.next_attempt_at is not None
                now = record.next_attempt_at
    finally:
        await service.close()

    assert record is not None
    assert record.status == "dead"
    assert record.attempts == MAX_ATTEMPTS
    assert record.next_attempt_at is None
    assert record.completed_at == now


async def test_idempotency_by_event_id():
    endpoint = _endpoint()
    event_id = uuid4()
    repository = InMemoryDeliveryRepository()
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, request=request)

    service = WebhookDeliveryService(
        repository, transport=httpx.MockTransport(handler)
    )
    try:
        first = await service.deliver(
            endpoint, event_id, "up", {"dev_eui": "aabbcc"}
        )
        second = await service.deliver(
            endpoint, event_id, "up", {"dev_eui": "aabbcc"}
        )
    finally:
        await service.close()

    assert len(calls) == 1
    assert first.id == second.id
    assert len(await repository.all()) == 1


async def test_disabled_endpoint_and_event_filter_skip_delivery():
    repository = InMemoryDeliveryRepository()
    service = WebhookDeliveryService(
        repository, transport=httpx.MockTransport(_ok_response)
    )
    disabled = _endpoint()
    disabled.enabled = False
    wrong_event = _endpoint(events=["join"])
    try:
        assert (
            await service.deliver(
                disabled, uuid4(), "up", {"dev_eui": "aabbcc"}
            )
            is None
        )
        assert (
            await service.deliver(
                wrong_event, uuid4(), "up", {"dev_eui": "aabbcc"}
            )
            is None
        )
    finally:
        await service.close()
    assert await repository.all() == []


async def test_delivery_failure_does_not_break_others():
    repository = InMemoryDeliveryRepository()
    ok_endpoint = _endpoint(secret=b"ok-secret")
    failing_endpoint = _endpoint(secret=b"fail-secret")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "fail.test":
            return httpx.Response(502, request=request)
        return httpx.Response(200, request=request)

    failing_endpoint.url = "https://fail.test/hook"
    service = WebhookDeliveryService(
        repository, transport=httpx.MockTransport(handler)
    )
    try:
        failed = await service.deliver(
            failing_endpoint, uuid4(), "up", {"dev_eui": "bad"}
        )
        succeeded = await service.deliver(
            ok_endpoint, uuid4(), "up", {"dev_eui": "good"}
        )
    finally:
        await service.close()

    assert failed is not None and failed.status == "failed"
    assert succeeded is not None and succeeded.status == "success"


async def test_redirect_response_is_not_followed():
    endpoint = _endpoint()
    event_id = uuid4()
    repository = InMemoryDeliveryRepository()
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            302,
            headers={"Location": "http://169.254.169.254/latest/meta-data"},
            request=request,
        )

    service = WebhookDeliveryService(
        repository, transport=httpx.MockTransport(handler)
    )
    try:
        record = await service.deliver(
            endpoint, event_id, "up", {"dev_eui": "aabbcc"}
        )
    finally:
        await service.close()

    assert record is not None
    assert record.status == "dead"
    assert record.last_status_code == 302
    assert record.last_error == "HTTP 302"
    assert len(seen) == 1


async def test_blocked_endpoint_url_does_not_attempt_request():
    endpoint = _endpoint()
    endpoint.url = "http://169.254.169.254/latest/meta-data"
    event_id = uuid4()
    repository = InMemoryDeliveryRepository()
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, request=request)

    service = WebhookDeliveryService(
        repository, transport=httpx.MockTransport(handler)
    )
    try:
        record = await service.deliver(
            endpoint, event_id, "up", {"dev_eui": "aabbcc"}
        )
    finally:
        await service.close()

    assert record is not None
    assert record.status == "failed"
    assert record.last_error is not None
    assert record.last_error.startswith("blocked destination:")
    assert calls == 0


def test_sign_payload_matches_stripe_style_hmac():
    secret = b"top-secret"
    body = b'{"dev_eui":"aabbcc"}'
    timestamp = 1700000000
    header = sign_payload(secret, timestamp, body)
    expected = hmac.new(
        secret,
        f"{timestamp}.".encode() + body,
        hashlib.sha256,
    ).hexdigest()
    assert header == f"t={timestamp},key_id=default,v1={expected}"


def test_retry_record_preserves_backoff_schedule():
    record = DeliveryRecord(
        id=None,
        webhook_id=uuid4(),
        application_id=uuid4(),
        event_id=uuid4(),
        event_type="up",
    )
    assert replace(record, attempts=1).attempts == 1
    assert BACKOFF_SCHEDULE[:6] == (5, 25, 120, 600, 1800, 3600)


async def test_ipv6_endpoint_url_is_delivered():
    endpoint = _endpoint()
    endpoint.url = "https://[2001:4860:4860::8888]/hook"
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, request=request)

    service = WebhookDeliveryService(
        InMemoryDeliveryRepository(),
        transport=httpx.MockTransport(handler),
    )
    try:
        record = await service.deliver(
            endpoint, uuid4(), "up", {"dev_eui": "aabbcc"}
        )
    finally:
        await service.close()

    assert record is not None
    assert record.status == "success"
    assert len(seen) == 1
    assert seen[0].url.host == "2001:4860:4860::8888"
