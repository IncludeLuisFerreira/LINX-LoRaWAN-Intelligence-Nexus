"""Testes do executor de retries automáticos de webhooks (#367)."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import httpx
import pytest
from linx_shared.models.webhook_endpoint import WebhookEndpoint

from telemetry_edge.webhook_delivery import (
    BACKOFF_SCHEDULE,
    MAX_ATTEMPTS,
    DeliveryRecord,
    WebhookDeliveryService,
)
from telemetry_edge.webhook_dispatch import WebhookDispatcher
from telemetry_edge.webhook_retry import (
    RedisRetryQueue,
    RetryEntry,
    WebhookRetryExecutor,
)

NOW = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)


class FakeRedisZset:
    """ZSET em memória para testar o RedisRetryQueue sem Redis externo."""

    def __init__(self) -> None:
        self._entries: dict[str, dict[str, float]] = {}

    async def zadd(self, key: str, mapping: dict[str, float]) -> int:
        entries = self._entries.setdefault(key, {})
        added = sum(1 for member in mapping if member not in entries)
        entries.update(mapping)
        return added

    async def zrangebyscore(
        self,
        key: str,
        min_: str | float,
        max_: str | float,
        *,
        start: int = 0,
        num: int | None = None,
    ) -> list[str]:
        upper = float(max_)
        entries = self._entries.get(key, {})
        ordered = sorted(
            (
                (score, member)
                for member, score in entries.items()
                if score <= upper
            ),
        )
        members = [member for _, member in ordered[start:]]
        return members if num is None else members[:num]

    async def zrem(self, key: str, member: str) -> int:
        return 1 if self._entries.get(key, {}).pop(member, None) else 0

    async def zcard(self, key: str) -> int:
        return len(self._entries.get(key, {}))


class InMemoryDeliveryRepository:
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


class InMemoryRetryQueue:
    """Fila determinística usada no lugar da ZSET Redis nos testes."""

    def __init__(self) -> None:
        self.entries: dict[tuple[UUID, UUID], RetryEntry] = {}

    async def schedule(self, entry: RetryEntry) -> None:
        self.entries[(entry.webhook_id, entry.event_id)] = entry

    async def pop_due(self, now: datetime, limit: int) -> list[RetryEntry]:
        due = [
            entry
            for entry in self.entries.values()
            if entry.next_attempt_at <= now
        ]
        due.sort(key=lambda entry: entry.next_attempt_at)
        selected = due[:limit]
        for entry in selected:
            self.entries.pop((entry.webhook_id, entry.event_id), None)
        return selected

    async def pending(self) -> int:
        return len(self.entries)


class FakeEndpointRepository:
    def __init__(self, endpoints: list[WebhookEndpoint]) -> None:
        self.endpoints = {endpoint.id: endpoint for endpoint in endpoints}

    async def get(self, webhook_id: UUID) -> WebhookEndpoint | None:
        return self.endpoints.get(webhook_id)

    async def list_enabled(
        self, application_id: UUID
    ) -> list[WebhookEndpoint]:
        return [
            endpoint
            for endpoint in self.endpoints.values()
            if endpoint.application_id == application_id and endpoint.enabled
        ]


def _endpoint(url: str = "https://example.test/hook") -> WebhookEndpoint:
    return WebhookEndpoint(
        id=uuid4(),
        application_id=uuid4(),
        url=url,
        secret=b"super-secret",
        events=["up"],
        enabled=True,
    )


def _build(
    handler,
    endpoint: WebhookEndpoint,
    *,
    now=NOW,
):
    repository = InMemoryDeliveryRepository()
    service = WebhookDeliveryService(
        repository,
        transport=httpx.MockTransport(handler),
        now_factory=lambda: now,
    )
    queue = InMemoryRetryQueue()
    endpoints = FakeEndpointRepository([endpoint])
    dispatcher = WebhookDispatcher(endpoints, service, retry_queue=queue)
    executor = WebhookRetryExecutor(
        queue,
        endpoints,
        service,
        now_factory=lambda: now,
    )
    return repository, service, queue, dispatcher, executor


async def test_failed_delivery_is_retried_after_backoff():
    endpoint = _endpoint()
    event_id = uuid4()
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if len(seen) == 1:
            return httpx.Response(503, request=request)
        return httpx.Response(200, request=request)

    repository, service, queue, dispatcher, executor = _build(
        handler, endpoint
    )
    try:
        await dispatcher.dispatch(
            str(endpoint.application_id),
            {
                "envelope_id": str(event_id),
                "event_type": "up",
                "dev_eui": "aabbcc",
            },
        )

        record = await repository.find(endpoint.id, event_id)
        assert record is not None
        assert record.status == "failed"
        assert record.next_attempt_at == NOW + timedelta(
            seconds=BACKOFF_SCHEDULE[0]
        )
        assert await queue.pending() == 1
        assert len(seen) == 1

        # Antes do vencimento nada é reenviado.
        assert await executor.run_once(now=NOW + timedelta(seconds=4)) == 0
        assert len(seen) == 1

        # No vencimento, reenvia com os mesmos headers idempotentes.
        assert (
            await executor.run_once(
                now=NOW + timedelta(seconds=BACKOFF_SCHEDULE[0])
            )
            == 1
        )
        assert len(seen) == 2
        assert seen[0].headers["X-Linx-Event-Id"] == str(event_id)
        assert (
            seen[0].headers["X-Linx-Event-Id"]
            == seen[1].headers["X-Linx-Event-Id"]
        )
        assert (
            seen[0].headers["X-Linx-Delivery"]
            == seen[1].headers["X-Linx-Delivery"]
        )
        record = await repository.find(endpoint.id, event_id)
        assert record is not None
        assert record.status == "success"
        assert record.attempts == 2
        # Sucesso encerra os retries.
        assert await queue.pending() == 0
        assert await executor.run_once(now=NOW + timedelta(hours=1)) == 0
    finally:
        await service.close()


async def test_success_first_time_never_schedules_retry():
    endpoint = _endpoint()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(204, request=request)

    _, service, queue, dispatcher, executor = _build(handler, endpoint)
    try:
        await dispatcher.dispatch(
            str(endpoint.application_id),
            {"envelope_id": str(uuid4()), "event_type": "up"},
        )
        assert await queue.pending() == 0
        assert await executor.run_once(now=NOW + timedelta(hours=1)) == 0
    finally:
        await service.close()


async def test_dead_after_max_attempts_and_not_rescheduled():
    endpoint = _endpoint()
    event_id = uuid4()
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(500, request=request)

    repository, service, queue, dispatcher, executor = _build(
        handler, endpoint
    )
    try:
        await dispatcher.dispatch(
            str(endpoint.application_id),
            {"envelope_id": str(event_id), "event_type": "up"},
        )
        for _ in range(MAX_ATTEMPTS * 2):
            record = await repository.find(endpoint.id, event_id)
            assert record is not None
            if record.status == "dead":
                break
            assert record.next_attempt_at is not None
            await executor.run_once(now=record.next_attempt_at)

        record = await repository.find(endpoint.id, event_id)
        assert record is not None
        assert record.status == "dead"
        assert record.attempts == MAX_ATTEMPTS
        assert record.next_attempt_at is None
        assert calls == MAX_ATTEMPTS
        assert await queue.pending() == 0
        # Um ciclo extra não reenvia nem recria a entrada.
        assert await executor.run_once(now=NOW + timedelta(days=1)) == 0
        assert calls == MAX_ATTEMPTS
    finally:
        await service.close()


async def test_one_retry_failure_does_not_break_others():
    failing = _endpoint("https://fail.test/hook")
    healthy = _endpoint("https://ok.test/hook")
    event_fail = uuid4()
    event_ok = uuid4()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "fail.test":
            return httpx.Response(502, request=request)
        return httpx.Response(200, request=request)

    repository = InMemoryDeliveryRepository()
    service = WebhookDeliveryService(
        repository,
        transport=httpx.MockTransport(handler),
        now_factory=lambda: NOW,
    )
    queue = InMemoryRetryQueue()
    endpoints = FakeEndpointRepository([failing, healthy])
    executor = WebhookRetryExecutor(
        queue, endpoints, service, now_factory=lambda: NOW
    )
    try:
        record = DeliveryRecord(
            id=None,
            webhook_id=failing.id,
            application_id=failing.application_id,
            event_id=event_fail,
            event_type="up",
            status="failed",
            attempts=1,
            next_attempt_at=NOW,
        )
        await repository.save(record)
        await repository.save(
            DeliveryRecord(
                id=None,
                webhook_id=healthy.id,
                application_id=healthy.application_id,
                event_id=event_ok,
                event_type="up",
                status="failed",
                attempts=1,
                next_attempt_at=NOW,
            )
        )
        await queue.schedule(
            RetryEntry.from_delivery(
                failing, event_fail, "up", {"dev_eui": "bad"}, NOW
            )
        )
        await queue.schedule(
            RetryEntry.from_delivery(
                healthy, event_ok, "up", {"dev_eui": "good"}, NOW
            )
        )

        assert await executor.run_once(now=NOW) == 2

        failed = await repository.find(failing.id, event_fail)
        succeeded = await repository.find(healthy.id, event_ok)
        assert failed is not None and failed.status == "failed"
        assert failed.next_attempt_at == NOW + timedelta(
            seconds=BACKOFF_SCHEDULE[1]
        )
        assert succeeded is not None and succeeded.status == "success"
        # Só a entrega que falhou permanece agendada.
        assert await queue.pending() == 1
        assert list(queue.entries.values())[0].webhook_id == failing.id
    finally:
        await service.close()


async def test_disabled_endpoint_cancels_retry_as_dead():
    endpoint = _endpoint()
    event_id = uuid4()

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("endpoint desabilitado não deve receber HTTP")

    repository, service, queue, _, executor = _build(handler, endpoint)
    try:
        await repository.save(
            DeliveryRecord(
                id=None,
                webhook_id=endpoint.id,
                application_id=endpoint.application_id,
                event_id=event_id,
                event_type="up",
                status="failed",
                attempts=1,
                next_attempt_at=NOW,
            )
        )
        endpoint.enabled = False
        await queue.schedule(
            RetryEntry.from_delivery(
                endpoint, event_id, "up", {"dev_eui": "aabbcc"}, NOW
            )
        )

        assert await executor.run_once(now=NOW) == 1

        record = await repository.find(endpoint.id, event_id)
        assert record is not None
        assert record.status == "dead"
        assert record.next_attempt_at is None
        assert await queue.pending() == 0
    finally:
        await service.close()


async def test_retry_loop_is_stoppable_and_never_blocks_event_loop():
    endpoint = _endpoint("https://fail.test/hook")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, request=request)

    _, service, _, _, executor = _build(handler, endpoint)
    executor._poll_interval = 0.01
    stop = asyncio.Event()
    try:
        task = asyncio.create_task(executor.run(stop))
        ticks = 0
        for _ in range(3):
            await asyncio.sleep(0.02)
            ticks += 1
        stop.set()
        await asyncio.wait_for(task, timeout=1.0)
        assert task.done()
        assert ticks == 3
    finally:
        stop.set()
        await service.close()


async def test_redis_retry_queue_orders_and_removes_due_entries():
    client = FakeRedisZset()
    queue = RedisRetryQueue(client)
    endpoint = _endpoint()
    event_a, event_b = uuid4(), uuid4()
    await queue.schedule(
        RetryEntry.from_delivery(
            endpoint,
            event_a,
            "up",
            {"dev_eui": "a"},
            NOW + timedelta(seconds=30),
        )
    )
    await queue.schedule(
        RetryEntry.from_delivery(
            endpoint,
            event_b,
            "up",
            {"dev_eui": "b"},
            NOW - timedelta(seconds=5),
        )
    )
    assert await queue.pending() == 2

    due = await queue.pop_due(NOW, limit=10)
    assert [entry.event_id for entry in due] == [event_b]
    assert await queue.pending() == 1

    later = await queue.pop_due(NOW + timedelta(minutes=1), limit=10)
    assert [entry.event_id for entry in later] == [event_a]
    assert later[0].payload == {"dev_eui": "a"}
    assert await queue.pending() == 0


@pytest.mark.parametrize("attempt", [1, 2, 3])
def test_retry_entry_roundtrip_preserves_identity(attempt):
    endpoint = _endpoint()
    entry = RetryEntry.from_delivery(
        endpoint,
        uuid4(),
        "up",
        {"dev_eui": "aabbcc", "payload": {"temperature": 21.5}},
        NOW + timedelta(seconds=attempt * 5),
        attempts=attempt,
    )
    restored = RetryEntry.from_json(entry.to_json())
    assert restored.webhook_id == endpoint.id
    assert restored.application_id == endpoint.application_id
    assert restored.event_id == entry.event_id
    assert restored.payload == entry.payload
    assert restored.next_attempt_at == entry.next_attempt_at
    assert restored.attempts == attempt
