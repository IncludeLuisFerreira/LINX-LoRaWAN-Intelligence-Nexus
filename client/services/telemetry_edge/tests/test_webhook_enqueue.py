"""Testes do despacho de eventos do fan-out para webhooks (H2)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from linx_shared.models.webhook_endpoint import WebhookEndpoint

from telemetry_edge.webhook_delivery import DeliveryRecord
from telemetry_edge.webhook_dispatch import (
    WebhookDispatcher,
    WebhookWorker,
    event_identity,
)


def _endpoint(
    application_id: UUID,
    *,
    enabled: bool = True,
    events: list[str] | None = None,
) -> WebhookEndpoint:
    return WebhookEndpoint(
        id=uuid4(),
        application_id=application_id,
        url="https://example.test/hook",
        secret=b"secret",
        events=events or ["up"],
        enabled=enabled,
    )


def _event(
    event_type: str = "up",
    *,
    app_id: UUID,
    envelope_id: str | None = None,
) -> dict:
    return {
        "app_id": str(app_id),
        "dev_eui": "aabbcc",
        "event_type": event_type,
        "payload": {"temperature": 21.0},
        "timestamp": "2026-12-12T12:00:00+00:00",
        "rssi": -41,
        "snr": 9.0,
        "envelope_id": envelope_id,
    }


class FakeEndpointRepository:
    def __init__(self, endpoints: list[WebhookEndpoint]) -> None:
        self.endpoints = endpoints

    async def list_enabled(
        self, application_id: UUID
    ) -> list[WebhookEndpoint]:
        return [
            endpoint
            for endpoint in self.endpoints
            if endpoint.application_id == application_id and endpoint.enabled
        ]


@dataclass
class FakeDeliveryService:
    calls: list[tuple] = field(default_factory=list)
    failing_webhook_ids: set[UUID] = field(default_factory=set)

    async def deliver(
        self,
        endpoint: WebhookEndpoint,
        event_id: UUID,
        event_type: str,
        payload: dict,
    ):
        if endpoint.id in self.failing_webhook_ids:
            raise RuntimeError("integrador fora do ar")
        self.calls.append((endpoint, event_id, event_type, payload))
        return object()


async def test_event_enqueues_for_enabled_endpoint():
    app_id = uuid4()
    endpoint = _endpoint(app_id)
    delivery = FakeDeliveryService()
    dispatcher = WebhookDispatcher(
        FakeEndpointRepository([endpoint]), delivery
    )
    event = _event(app_id=app_id, envelope_id=str(uuid4()))

    dispatched = await dispatcher.dispatch(str(app_id), event)

    assert dispatched == 1
    assert len(delivery.calls) == 1
    called_endpoint, event_id, event_type, payload = delivery.calls[0]
    assert called_endpoint.id == endpoint.id
    assert event_id == UUID(event["envelope_id"])
    assert event_type == "up"
    assert payload == event


async def test_disabled_endpoint_skipped():
    app_id = uuid4()
    enabled = _endpoint(app_id)
    disabled = _endpoint(app_id, enabled=False)
    delivery = FakeDeliveryService()
    dispatcher = WebhookDispatcher(
        FakeEndpointRepository([enabled, disabled]), delivery
    )

    dispatched = await dispatcher.dispatch(str(app_id), _event(app_id=app_id))

    assert dispatched == 1
    assert [call[0].id for call in delivery.calls] == [enabled.id]


async def test_event_filter_by_type():
    app_id = uuid4()
    up_endpoint = _endpoint(app_id, events=["up"])
    join_endpoint = _endpoint(app_id, events=["join"])
    delivery = FakeDeliveryService()
    dispatcher = WebhookDispatcher(
        FakeEndpointRepository([up_endpoint, join_endpoint]), delivery
    )

    dispatched = await dispatcher.dispatch(
        str(app_id), _event("join", app_id=app_id)
    )

    assert dispatched == 1
    assert delivery.calls[0][0].id == join_endpoint.id
    assert delivery.calls[0][2] == "join"


async def test_generated_event_id_is_stable_without_envelope_id():
    app_id = uuid4()
    event = _event(app_id=app_id)
    first = event_identity(str(app_id), event)
    second = event_identity(str(app_id), dict(event))
    assert first == second
    assert first != event_identity(str(uuid4()), event)


async def test_other_application_endpoint_never_receives_event():
    app_id = uuid4()
    other = _endpoint(uuid4())
    delivery = FakeDeliveryService()
    dispatcher = WebhookDispatcher(FakeEndpointRepository([other]), delivery)
    assert await dispatcher.dispatch(str(app_id), _event(app_id=app_id)) == 0


async def test_transient_failure_schedules_retry():
    app_id = uuid4()
    endpoint = _endpoint(app_id)
    event = _event(app_id=app_id, envelope_id=str(uuid4()))
    now = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)
    retry_at = now + timedelta(seconds=5)

    class FailingDelivery:
        async def deliver(self, endpoint, event_id, event_type, payload):
            return DeliveryRecord(
                id=1,
                webhook_id=endpoint.id,
                application_id=endpoint.application_id,
                event_id=event_id,
                event_type=event_type,
                status="failed",
                attempts=1,
                last_status_code=503,
                next_attempt_at=retry_at,
            )

    class RecordingRetryQueue:
        def __init__(self) -> None:
            self.entries: list = []

        async def schedule(self, entry) -> None:
            self.entries.append(entry)

    queue = RecordingRetryQueue()
    dispatcher = WebhookDispatcher(
        FakeEndpointRepository([endpoint]),
        FailingDelivery(),
        retry_queue=queue,
    )

    dispatched = await dispatcher.dispatch(str(app_id), event)

    assert dispatched == 1
    assert len(queue.entries) == 1
    scheduled = queue.entries[0]
    assert scheduled.webhook_id == endpoint.id
    assert scheduled.event_id == UUID(event["envelope_id"])
    assert scheduled.next_attempt_at == retry_at
    assert scheduled.attempts == 1


async def test_one_delivery_failure_does_not_break_others():
    import pytest

    from telemetry_edge.webhook_dispatch import WebhookDispatchError

    app_id = uuid4()
    failing = _endpoint(app_id)
    healthy = _endpoint(app_id)
    delivery = FakeDeliveryService(failing_webhook_ids={failing.id})
    dispatcher = WebhookDispatcher(
        FakeEndpointRepository([failing, healthy]), delivery
    )

    with pytest.raises(WebhookDispatchError):
        await dispatcher.dispatch(str(app_id), _event(app_id=app_id))

    assert [call[0].id for call in delivery.calls] == [healthy.id]


class FakeFanout:
    def __init__(self, queues: dict[str, list[dict]]) -> None:
        self.queues = queues

    @property
    def client(self):
        fanout = self

        class _Client:
            async def scan_iter(self, match=None, count=None):
                for key in list(fanout.queues):
                    yield key

        return _Client()

    async def dequeue_webhook(self, app_id: str):
        queue = self.queues.get(f"linx.telemetry.webhooks.{app_id}", [])
        return queue.pop(0) if queue else None


async def test_worker_consume_e_despacha_eventos_da_fila():
    app_id = uuid4()
    endpoint = _endpoint(app_id)
    delivery = FakeDeliveryService()
    dispatcher = WebhookDispatcher(
        FakeEndpointRepository([endpoint]), delivery
    )
    queue_key = f"linx.telemetry.webhooks.{app_id}"
    fanout = FakeFanout({queue_key: [_event(app_id=app_id)]})
    worker = WebhookWorker(fanout, dispatcher, batch_size=10)

    processed = await worker.run_once()

    assert processed == 1
    assert len(delivery.calls) == 1
    assert fanout.queues[queue_key] == []


async def test_worker_isola_excecao_de_um_evento():
    app_id = uuid4()
    queue_key = f"linx.telemetry.webhooks.{app_id}"
    fanout = FakeFanout({queue_key: [_event(app_id=app_id)]})

    class BrokenDispatcher:
        async def dispatch(self, app_id: str, event: dict) -> int:
            raise RuntimeError("falha inesperada")

    worker = WebhookWorker(fanout, BrokenDispatcher(), batch_size=10)
    assert await worker.run_once() == 0
