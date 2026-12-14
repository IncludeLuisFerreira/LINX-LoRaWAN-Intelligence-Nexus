"""Dispatch, cache e worker de integrações de board (#TBD)."""

from datetime import datetime, timezone
from uuid import UUID, uuid4

from telemetry_edge.board_delivery import BoardDeliveryService
from telemetry_edge.board_dispatch import BoardDispatcher, IntegrationCache
from telemetry_edge.board_retry import BoardRetryEntry
from telemetry_edge.boards.base import (
    BoardIntegrationRuntime,
    BoardSendResult,
)

APP = UUID("0b9d1f2e-3c4d-4e5f-8a9b-0c1d2e3f4a5b")
INTEGRATION = UUID("11111111-1111-4111-8111-111111111111")
NOW = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)


def _runtime(app_id=APP, tokens=None):
    return BoardIntegrationRuntime(
        id=INTEGRATION,
        application_id=app_id,
        kind="thingsboard",
        config={"base_url": "https://tb.test", "events": ["up"]},
        credentials={
            "device_tokens": (
                tokens if tokens is not None else {"aabbcc": "tok"}
            )
        },
        enabled=True,
    )


def _event(payload, *, app_id=APP, dev_eui="aabbcc", event_type="up"):
    return {
        "app_id": str(app_id),
        "dev_eui": dev_eui,
        "event_type": event_type,
        "payload": payload,
        "timestamp": "2026-12-13T12:00:00+00:00",
        "rssi": -98,
        "snr": 7.5,
        "envelope_id": str(uuid4()),
    }


def _outbound():
    return {
        "app_id": str(APP),
        "device_name": "aabbcc",
        "event_type": "up",
        "timestamp_ms": 1,
        "values": {"v": 2},
        "rssi": None,
        "snr": None,
        "envelope_id": None,
    }


def _entry_events():
    return [{"event_id": str(uuid4()), "outbound": _outbound()}]


class FakeIntegrationRepo:
    def __init__(self, runtimes):
        self.runtimes = runtimes

    async def list_enabled(self, application_id):
        return [r for r in self.runtimes if r.application_id == application_id]

    async def get(self, integration_id):
        return next((r for r in self.runtimes if r.id == integration_id), None)


class FakeDeliveryRepo:
    def __init__(self):
        self.records = {}

    async def find(self, integration_id, event_id):
        return self.records.get((integration_id, event_id))

    async def save(self, record):
        self.records[(record.integration_id, record.event_id)] = record
        return record


class FakeAdapter:
    kind = "thingsboard"

    def __init__(self, result=None):
        self.calls = []
        self.result = result or BoardSendResult("success", 200)

    async def send(self, runtime, items):
        self.calls.append((runtime.id, items))
        return self.result

    async def close(self):
        return None


class FakeRetryQueue:
    def __init__(self):
        self.scheduled = []

    async def schedule(self, entry):
        self.scheduled.append(entry)


def _dispatcher(adapter, *, runtimes=None, queue=None, delivery_repo=None):
    runtimes = runtimes if runtimes is not None else [_runtime()]
    cache = IntegrationCache(FakeIntegrationRepo(runtimes), ttl_seconds=30.0)
    repo = delivery_repo or FakeDeliveryRepo()
    deliveries = BoardDeliveryService(repo, now_factory=lambda: NOW)
    return BoardDispatcher(
        cache,
        {"thingsboard": adapter},
        deliveries,
        queue,
    )


async def test_dispatches_numeric_event_to_enabled_integration():
    adapter = FakeAdapter()
    dispatcher = _dispatcher(adapter)

    sent = await dispatcher.dispatch(APP, _event({"temperature": 21.5}))

    assert sent == 1
    _, items = adapter.calls[0]
    assert items[0].values["temperature"] == 21.5
    assert items[0].app_id == str(APP)


async def test_skips_string_only_payload():
    adapter = FakeAdapter()
    dispatcher = _dispatcher(adapter)

    assert await dispatcher.dispatch(APP, _event({"payload_raw": "AA=="})) == 0
    assert adapter.calls == []


async def test_skips_unmapped_device():
    adapter = FakeAdapter()
    dispatcher = _dispatcher(adapter, runtimes=[_runtime(tokens={})])

    assert await dispatcher.dispatch(APP, _event({"v": 1})) == 0
    assert adapter.calls == []


async def test_other_app_never_receives():
    adapter = FakeAdapter()
    dispatcher = _dispatcher(adapter)

    assert await dispatcher.dispatch(uuid4(), _event({"v": 1})) == 0
    assert adapter.calls == []


async def test_disabled_integration_is_not_listed():
    from dataclasses import replace

    adapter = FakeAdapter()
    runtime = replace(_runtime(), enabled=False)
    dispatcher = _dispatcher(adapter, runtimes=[runtime])

    assert await dispatcher.dispatch(APP, _event({"v": 1})) == 0


async def test_retry_schedules_single_entry_for_batch():
    adapter = FakeAdapter(BoardSendResult("retry", 500, "x"))
    queue = FakeRetryQueue()
    dispatcher = _dispatcher(adapter, queue=queue)

    await dispatcher.dispatch(APP, _event({"v": 1}))

    assert len(queue.scheduled) == 1
    assert len(queue.scheduled[0].events) == 1
    assert "event_id" in queue.scheduled[0].events[0]


async def test_batches_multiple_events_per_device():
    adapter = FakeAdapter()
    dispatcher = _dispatcher(adapter)

    sent = await dispatcher.dispatch_many(
        APP, [_event({"v": 1}), _event({"v": 2})]
    )

    assert sent == 1
    assert len(adapter.calls) == 1
    assert len(adapter.calls[0][1]) == 2


async def test_duplicate_event_is_sent_once():
    adapter = FakeAdapter()
    dispatcher = _dispatcher(adapter)
    event = _event({"v": 1})

    assert await dispatcher.dispatch(APP, event) == 1
    assert await dispatcher.dispatch(APP, event) == 0
    assert len(adapter.calls) == 1


async def test_retry_then_success_ends_terminal_with_one_entry():
    adapter = FakeAdapter(BoardSendResult("retry", 500, "x"))
    queue = FakeRetryQueue()
    repo = FakeDeliveryRepo()
    dispatcher = _dispatcher(adapter, queue=queue, delivery_repo=repo)
    event = _event({"v": 1})

    await dispatcher.dispatch(APP, event)
    assert len(queue.scheduled) == 1

    adapter.result = BoardSendResult("success", 200)
    await dispatcher.redeliver(queue.scheduled[0])

    assert len(queue.scheduled) == 1
    assert all(r.status == "success" for r in repo.records.values())


async def test_redeliver_skips_disabled_integration():
    from dataclasses import replace

    adapter = FakeAdapter()
    dispatcher = _dispatcher(
        adapter, runtimes=[replace(_runtime(), enabled=False)]
    )
    entry = BoardRetryEntry(INTEGRATION, APP, "aabbcc", _entry_events(), NOW)

    assert await dispatcher.redeliver(entry) == 0
    assert adapter.calls == []


async def test_redeliver_skips_cross_app_entry():
    adapter = FakeAdapter()
    dispatcher = _dispatcher(adapter)
    entry = BoardRetryEntry(
        INTEGRATION, uuid4(), "aabbcc", _entry_events(), NOW
    )

    assert await dispatcher.redeliver(entry) == 0
    assert adapter.calls == []


async def test_redeliver_success_marks_records():
    adapter = FakeAdapter()
    dispatcher = _dispatcher(adapter)
    entry = BoardRetryEntry(INTEGRATION, APP, "aabbcc", _entry_events(), NOW)

    assert await dispatcher.redeliver(entry) == 1
    assert adapter.calls[0][1][0].values == {"v": 2}


async def test_redeliver_isolates_adapter_failure():
    class Broken(FakeAdapter):
        async def send(self, runtime, items):
            raise RuntimeError("boom")

    dispatcher = _dispatcher(Broken())
    entry = BoardRetryEntry(INTEGRATION, APP, "aabbcc", _entry_events(), NOW)

    assert await dispatcher.redeliver(entry) == 0
