"""Testes de resiliência do SSE/stream durável com Redis real (#447)."""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from telemetry_edge.config import ConsumerSettings
from telemetry_edge.fanout import Fanout, stream_channel
from telemetry_edge.main import create_app
from telemetry_edge.models import TelemetryItem, parse_timestamp
from telemetry_edge.store import _parse_cursor
from telemetry_edge.stream import event_stream
from tests.tokens import token_for

BASE_TIME = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)


def _redis_url() -> str:
    url = os.environ.get("TELEMETRY_TEST_REDIS_URL")
    if not url:
        pytest.skip("TELEMETRY_TEST_REDIS_URL não configurado")
    return url


def _app(prefix: str = "app") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


def _item(
    n: int,
    *,
    dev_eui: str = "aa",
    event_type: str = "up",
    base: datetime = BASE_TIME,
    app_id: str | None = None,
) -> TelemetryItem:
    return TelemetryItem(
        dev_eui=dev_eui,
        event_type=event_type,
        payload={"n": n, "app": app_id},
        timestamp=base + timedelta(seconds=n),
        rssi=-41,
        snr=9.0,
    )


def _row(
    app_id: str,
    item: TelemetryItem,
    *,
    n: int | None = None,
) -> dict:
    return {
        "time": item.timestamp,
        "app_id": app_id,
        "dev_eui": item.dev_eui,
        "event_type": item.event_type,
        "payload": {"n": n if n is not None else item.payload["n"]},
        "rssi": item.rssi,
        "snr": item.snr,
    }


class MemoryStore:
    """Store em memória com a mesma semântica keyset ASC do store real."""

    def __init__(
        self,
        rows: list[dict] | None = None,
        *,
        gate: asyncio.Event | None = None,
        delay: float = 0.0,
    ) -> None:
        self.rows = [dict(row) for row in (rows or [])]
        self.calls: list[dict] = []
        self.gate = gate
        self.delay = delay
        self.entered = asyncio.Event()

    async def query_ascending(
        self,
        app_id: str,
        *,
        after: str | None = None,
        until: str | None = None,
        limit: int = 100,
    ) -> list[dict]:
        self.calls.append(
            {"app_id": app_id, "after": after, "until": until, "limit": limit}
        )
        self.entered.set()
        if self.gate is not None:
            await self.gate.wait()
        if self.delay:
            await asyncio.sleep(self.delay)
        if not app_id:
            raise ValueError("app_id é obrigatório")
        after_ts, after_dev, after_event = _parse_cursor(after)
        until_ts, until_dev, until_event = _parse_cursor(until)
        matched = []
        for row in self.rows:
            if str(row["app_id"]) != app_id:
                continue
            row_time = parse_timestamp(row["time"])
            if after_ts is not None:
                if row_time < after_ts:
                    continue
                if row_time == after_ts:
                    if after_dev is None or after_event is None:
                        continue
                    if (row["dev_eui"], row["event_type"]) <= (
                        after_dev,
                        after_event,
                    ):
                        continue
            if until_ts is not None:
                if row_time > until_ts:
                    continue
                if row_time == until_ts and until_dev is not None:
                    if (row["dev_eui"], row["event_type"]) > (
                        until_dev,
                        until_event,
                    ):
                        continue
            matched.append(row)
        matched.sort(
            key=lambda row: (
                parse_timestamp(row["time"]),
                row["dev_eui"],
                row["event_type"],
            )
        )
        return matched[:limit]


def _settings(**overrides) -> ConsumerSettings:
    base = ConsumerSettings(
        _env_file=None,  # type: ignore[call-arg]
        app_id="app-a",
        rabbit_url="amqp://tenant:ci-rabbit-pass@localhost:5672/%2f",
        db_password="ci-tenant-db-pass",
        stream_heartbeat_seconds=0.05,
        stream_resume_limit=10,
        stream_backfill_max_pages=5,
        stream_backfill_timeout_seconds=2.0,
        stream_buffer_limit=100,
    )
    return base.model_copy(update=overrides)


async def _fanout(url: str, **kwargs) -> Fanout:
    fanout = Fanout(url, **kwargs)
    await fanout.connect()
    return fanout


async def _read(stream, timeout: float = 2.0) -> str:
    return await asyncio.wait_for(anext(stream), timeout=timeout)


async def _read_non_ping(stream, timeout: float = 2.0) -> str:
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise asyncio.TimeoutError
        frame = await _read(stream, timeout=remaining)
        if frame.strip() == ": ping":
            continue
        return frame


async def _read_event(stream, timeout: float = 2.0) -> tuple[str | None, dict]:
    frame = await _read_non_ping(stream, timeout=timeout)
    lines = frame.splitlines()
    event_id = next(
        (line[4:] for line in lines if line.startswith("id: ")), None
    )
    data = json.loads(
        next(line[6:] for line in lines if line.startswith("data: "))
    )
    return event_id, data


async def _read_gap(stream, timeout: float = 2.0) -> dict:
    frame = await _read_non_ping(stream, timeout=timeout)
    lines = frame.splitlines()
    assert "event: gap" in lines
    assert not any(line.startswith("id: ") for line in lines)
    return json.loads(
        next(line[6:] for line in lines if line.startswith("data: "))
    )


async def _wait_until(predicate, timeout: float = 2.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError("condição não satisfeita a tempo")
        await asyncio.sleep(0.01)


async def test_fanout_xread_block_reissues_and_multi_replica_receives():
    url = _redis_url()
    app_id = _app("multi")
    fanout_a = await _fanout(url, block_ms=30, maxlen=50)
    fanout_b = await _fanout(url, block_ms=30, maxlen=50)
    sub_a = fanout_a.subscribe(app_id, after_id="0-0")
    sub_b = fanout_b.subscribe(app_id, after_id="0-0")
    task_a = asyncio.create_task(anext(sub_a))
    task_b = asyncio.create_task(anext(sub_b))
    try:
        await asyncio.sleep(0.15)
        assert not task_a.done() and not task_b.done()
        published_id = await fanout_a.publish(app_id, _item(1))
        event_a, event_b = await asyncio.wait_for(
            asyncio.gather(task_a, task_b), timeout=2.0
        )
        assert event_a.item.payload["n"] == 1
        assert event_b.item.payload["n"] == 1
        assert event_a.stream_id == event_b.stream_id == published_id
        assert event_a.cursor == event_b.cursor
    finally:
        await sub_a.aclose()
        await sub_b.aclose()
        await fanout_a.close()
        await fanout_b.close()


async def test_fanout_cancel_and_connection_limit_release_subscribers():
    url = _redis_url()
    app_id = _app("limit")
    fanout = await _fanout(url, block_ms=40, max_connections=1, maxlen=50)
    sub1 = fanout.subscribe(app_id, after_id="0-0")
    task1 = asyncio.create_task(anext(sub1))
    sub2 = None
    task2 = None
    try:
        await _wait_until(lambda: fanout.active_connections == 1)
        sub2 = fanout.subscribe(app_id, after_id="0-0")
        task2 = asyncio.create_task(anext(sub2))
        await asyncio.sleep(0.1)
        assert not task2.done()
        await fanout.publish(app_id, _item(1))
        event1 = await asyncio.wait_for(task1, timeout=2.0)
        assert event1.item.payload["n"] == 1
        await sub1.aclose()
        await _wait_until(lambda: fanout.active_connections == 0)
        event2 = await asyncio.wait_for(task2, timeout=2.0)
        assert event2.item.payload["n"] == 1
        assert fanout.active_connections == 1
    finally:
        if task1 is not None and not task1.done():
            task1.cancel()
        if task2 is not None and not task2.done():
            task2.cancel()
        await sub1.aclose()
        if sub2 is not None:
            await sub2.aclose()
        await fanout.close()
        assert fanout.active_connections == 0


async def test_fanout_isolates_apps():
    url = _redis_url()
    app_a = _app("a")
    app_b = _app("b")
    fanout = await _fanout(url, block_ms=30, maxlen=50)
    sub_a = fanout.subscribe(app_a, after_id="0-0")
    sub_b = fanout.subscribe(app_b, after_id="0-0")
    task_a = asyncio.create_task(anext(sub_a))
    task_b = asyncio.create_task(anext(sub_b))
    try:
        await fanout.publish(app_a, _item(1))
        event_a = await asyncio.wait_for(task_a, timeout=2.0)
        assert event_a.app_id == app_a
        assert event_a.item.payload["n"] == 1
        await asyncio.sleep(0.1)
        assert not task_b.done()
        await fanout.publish(app_b, _item(2))
        event_b = await asyncio.wait_for(task_b, timeout=2.0)
        assert event_b.app_id == app_b
        assert event_b.item.payload["n"] == 2
    finally:
        await sub_a.aclose()
        await sub_b.aclose()
        await fanout.close()


async def test_reconnect_over_50_by_stream_id_dedups_stream_and_store():
    url = _redis_url()
    app_id = _app("resume")
    settings = _settings(stream_resume_limit=7, stream_backfill_max_pages=20)
    fanout = await _fanout(url, block_ms=30, maxlen=200)
    items = [_item(n, app_id=app_id) for n in range(1, 61)]
    ids = []
    for item in items:
        ids.append(await fanout.publish(app_id, item))
    store = MemoryStore([_row(app_id, item) for item in items])
    # Reconecta no evento 10: 50 eventos estritamente posteriores.
    stream = event_stream(
        fanout,
        app_id,
        last_event_id=ids[9],
        store=store,
        app_settings=settings,
    )
    received = []
    try:
        for _ in range(50):
            event_id, data = await _read_event(stream)
            received.append((event_id, data["cursor"], data["payload"]["n"]))
        assert [entry[2] for entry in received] == list(range(11, 61))
        assert len({entry[1] for entry in received}) == 50
        assert all(entry[0] in ids for entry in received)
        assert len(store.calls) > 1
    finally:
        await stream.aclose()
        await fanout.close()


async def test_reconnect_over_50_legacy_and_timestamp_only_semantics():
    url = _redis_url()
    app_id = _app("legacy")
    settings = _settings(stream_resume_limit=7, stream_backfill_max_pages=20)
    fanout = await _fanout(url, block_ms=30, maxlen=200)
    items = [_item(n, app_id=app_id) for n in range(1, 61)]
    for item in items:
        await fanout.publish(app_id, item)
    store = MemoryStore([_row(app_id, item) for item in items])
    cursor = items[9].cursor
    stream = event_stream(
        fanout,
        app_id,
        last_event_id=cursor,
        store=store,
        app_settings=settings,
    )
    received = []
    try:
        for _ in range(50):
            _, data = await _read_event(stream)
            received.append(data["payload"]["n"])
        assert received == list(range(11, 61))
    finally:
        await stream.aclose()
        await fanout.close()

    # Timestamp puro: exclusivo no instante inteiro (eventos no mesmo
    # timestamp não são retomados; somente os estritamente posteriores).
    ts_app = _app("ts")
    same_time_rows = [
        _row(ts_app, _item(100, app_id=ts_app)),
        _row(ts_app, _item(100, dev_eui="bb", app_id=ts_app)),
        _row(ts_app, _item(101, app_id=ts_app)),
    ]
    store_ts = MemoryStore(same_time_rows)
    fanout_ts = await _fanout(url, block_ms=30, maxlen=200)
    stream_ts = event_stream(
        fanout_ts,
        ts_app,
        last_event_id=(BASE_TIME + timedelta(seconds=100)).isoformat(),
        store=store_ts,
        app_settings=settings,
    )
    try:
        _, data = await _read_event(stream_ts)
        assert data["payload"]["n"] == 101
        cursor_value = data["cursor"]
        assert cursor_value.startswith(
            (BASE_TIME + timedelta(seconds=101)).isoformat()
        )
    finally:
        await stream_ts.aclose()
        await fanout_ts.close()


async def test_trim_during_connection_emits_gap_and_backfills_from_store():
    url = _redis_url()
    app_id = _app("trim")
    settings = _settings(stream_resume_limit=5, stream_backfill_max_pages=5)
    fanout = await _fanout(url, block_ms=30, maxlen=50)
    item_a = _item(1, app_id=app_id)
    missing = _item(2, app_id=app_id)
    store = MemoryStore([_row(app_id, item_a)])
    stream = event_stream(fanout, app_id, store=store, app_settings=settings)
    task = asyncio.create_task(_read_event(stream))
    try:
        await asyncio.sleep(0.05)
        await fanout.publish(app_id, item_a)
        frame_a_id, frame_a = await asyncio.wait_for(task, timeout=2.0)
        assert frame_a["payload"]["n"] == 1
        # Evento já não está no stream, mas está no store (fonte de verdade).
        store.rows.append(_row(app_id, missing))
        await fanout.client.xtrim(
            stream_channel(app_id), maxlen=0, approximate=False
        )
        gap = await _read_gap(stream)
        assert gap["reason"] == "trimmed"
        assert gap["last_id"] == frame_a_id
        _, recovered = await _read_event(stream)
        assert recovered["payload"]["n"] == 2
        # Evento novo publicado após o trim segue ao vivo.
        item_c = _item(3, app_id=app_id)
        await fanout.publish(app_id, item_c)
        _, live = await _read_event(stream)
        assert live["payload"]["n"] == 3
    finally:
        await stream.aclose()
        await _wait_until(lambda: fanout.active_connections == 0)
        await fanout.close()


async def test_initial_trimmed_stream_id_emits_gap_then_retained_events():
    url = _redis_url()
    app_id = _app("triminit")
    settings = _settings(stream_resume_limit=5, stream_backfill_max_pages=5)
    fanout = await _fanout(url, block_ms=30, maxlen=50)
    first = _item(1, app_id=app_id)
    second = _item(2, app_id=app_id)
    first_id = await fanout.publish(app_id, first)
    await fanout.publish(app_id, second)
    await fanout.client.xtrim(
        stream_channel(app_id), maxlen=1, approximate=False
    )
    store = MemoryStore([])
    stream = event_stream(
        fanout,
        app_id,
        last_event_id=first_id,
        store=store,
        app_settings=settings,
    )
    try:
        gap = await _read_gap(stream)
        assert gap["reason"] == "trimmed"
        assert gap["last_id"] == first_id
        assert gap["cursor"] is None
        assert gap["oldest_id"] is not None
        _, data = await _read_event(stream)
        assert data["payload"]["n"] == 2
    finally:
        await stream.aclose()
        await fanout.close()


async def test_backfill_page_cap_emits_gap_backfill_limit():
    url = _redis_url()
    app_id = _app("cap")
    settings = _settings(
        stream_resume_limit=2,
        stream_backfill_max_pages=2,
        stream_backfill_timeout_seconds=2.0,
    )
    fanout = await _fanout(url, block_ms=30, maxlen=100)
    store = MemoryStore(
        [_row(app_id, _item(n, app_id=app_id)) for n in range(1, 11)]
    )
    cursor = _item(0, app_id=app_id).cursor
    stream = event_stream(
        fanout,
        app_id,
        last_event_id=cursor,
        store=store,
        app_settings=settings,
    )
    try:
        gap = await _read_gap(stream)
        assert gap["reason"] == "backfill_limit"
        assert gap["cursor"] == cursor
        assert len(store.calls) == 2
    finally:
        await stream.aclose()
        await fanout.close()


async def test_race_commit_and_publish_delivered_once_and_ordered():
    url = _redis_url()
    app_id = _app("race")
    settings = _settings(stream_resume_limit=5, stream_backfill_max_pages=5)
    fanout = await _fanout(url, block_ms=30, maxlen=100)
    gate = asyncio.Event()
    store = MemoryStore([], gate=gate)
    cursor = _item(0, app_id=app_id).cursor
    stream = event_stream(
        fanout,
        app_id,
        last_event_id=cursor,
        store=store,
        app_settings=settings,
    )
    read_task = asyncio.create_task(_read_event(stream))
    try:
        await asyncio.wait_for(store.entered.wait(), timeout=2.0)
        # Publicado durante o replay e ainda não commitado no store.
        during = _item(1, app_id=app_id)
        await fanout.publish(app_id, during)
        # Também commitado depois da query (simula commit tardio).
        gate.set()
        event_id, data = await asyncio.wait_for(read_task, timeout=2.0)
        assert data["payload"]["n"] == 1
        assert event_id
        store.rows.append(_row(app_id, during))
        # Duplicado do store/live não deve ser reemitido.
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(_read_event(stream), timeout=0.15)
    finally:
        await stream.aclose()
        await fanout.close()


async def test_burst_during_replay_dedups_and_preserves_order():
    url = _redis_url()
    app_id = _app("burst")
    settings = _settings(
        stream_resume_limit=5,
        stream_backfill_max_pages=20,
        stream_buffer_limit=200,
    )
    fanout = await _fanout(url, block_ms=30, maxlen=200)
    gate = asyncio.Event()
    rows = [_row(app_id, _item(n, app_id=app_id)) for n in range(1, 26)]
    store = MemoryStore(rows, gate=gate)
    cursor = _item(0, app_id=app_id).cursor
    stream = event_stream(
        fanout,
        app_id,
        last_event_id=cursor,
        store=store,
        app_settings=settings,
    )
    first_task = asyncio.create_task(_read_event(stream))
    try:
        await asyncio.wait_for(store.entered.wait(), timeout=2.0)
        for n in range(1, 26):
            await fanout.publish(app_id, _item(n, app_id=app_id))
        gate.set()
        received = []
        for _ in range(25):
            task = first_task if not received else None
            if task is not None:
                _, data = await asyncio.wait_for(task, timeout=2.0)
            else:
                _, data = await _read_event(stream)
            received.append(data["payload"]["n"])
        assert received == list(range(1, 26))
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(_read_event(stream), timeout=0.15)
    finally:
        await stream.aclose()
        await fanout.close()


async def test_buffer_overflow_emits_gap_and_frees_subscriber():
    url = _redis_url()
    app_id = _app("overflow")
    settings = _settings(
        stream_resume_limit=5,
        stream_backfill_max_pages=5,
        stream_buffer_limit=2,
    )
    fanout = await _fanout(url, block_ms=30, maxlen=100)
    gate = asyncio.Event()
    store = MemoryStore([_row(app_id, _item(1, app_id=app_id))], gate=gate)
    cursor = _item(0, app_id=app_id).cursor
    stream = event_stream(
        fanout,
        app_id,
        last_event_id=cursor,
        store=store,
        app_settings=settings,
    )
    read_task = asyncio.create_task(_read_gap(stream))
    try:
        await asyncio.wait_for(store.entered.wait(), timeout=2.0)
        for n in range(2, 8):
            await fanout.publish(app_id, _item(n, app_id=app_id))
        await _wait_until(lambda: fanout.active_connections == 1)
        await asyncio.sleep(0.1)
        gate.set()
        gap = await asyncio.wait_for(read_task, timeout=2.0)
        assert gap["reason"] == "backfill_limit"
        with pytest.raises(StopAsyncIteration):
            await asyncio.wait_for(anext(stream), timeout=1.0)
        await _wait_until(lambda: fanout.active_connections == 0)
    finally:
        await stream.aclose()
        await fanout.close()


async def test_invalid_last_event_id_is_400_and_app_scope_still_enforced():
    from fastapi import HTTPException

    from telemetry_edge.stream import parse_last_event_id

    assert (
        parse_last_event_id("1700000000000-0").stream_id == "1700000000000-0"
    )
    assert (
        parse_last_event_id("2026-12-12T12:00:00+00:00|aa|up").kind == "legacy"
    )
    assert parse_last_event_id("2026-12-12T12:00:00+00:00").cursor is not None
    for bad in ("not-a-date", "1-2-3", "2026-12-12|a", "|a|up"):
        with pytest.raises(HTTPException) as exc:
            parse_last_event_id(bad)
        assert exc.value.status_code == 400


async def test_store_only_backfill_omits_id_and_resumes_by_payload_cursor():
    url = _redis_url()
    app_id = _app("backfill")
    settings = _settings(stream_resume_limit=5, stream_backfill_max_pages=5)
    fanout = await _fanout(url, block_ms=30, maxlen=50)
    item0 = _item(0, app_id=app_id)
    item1 = _item(1, app_id=app_id)
    item2 = _item(2, app_id=app_id)
    store = MemoryStore([_row(app_id, item1), _row(app_id, item2)])
    stream = event_stream(
        fanout,
        app_id,
        last_event_id=item0.cursor,
        store=store,
        app_settings=settings,
    )
    try:
        id1, data1 = await _read_event(stream)
        id2, data2 = await _read_event(stream)
        assert id1 is None and id2 is None
        assert data1["payload"]["n"] == 1
        assert data1["cursor"] == item1.cursor
        assert data2["payload"]["n"] == 2
        assert data2["cursor"] == item2.cursor
    finally:
        await stream.aclose()

    # Retoma a partir do cursor composto do evento vindo do backfill.
    resumed = event_stream(
        fanout,
        app_id,
        last_event_id=data1["cursor"],
        store=store,
        app_settings=settings,
    )
    try:
        event_id, data = await _read_event(resumed)
        assert event_id is None
        assert data["payload"]["n"] == 2
    finally:
        await resumed.aclose()
        await fanout.close()


async def test_future_last_event_id_is_400_and_never_xreads_future():
    url = _redis_url()
    app_id = _app("future")
    settings = _settings(
        app_id=app_id,
        stream_resume_limit=5,
        stream_backfill_max_pages=5,
    )
    settings = settings.model_copy(
        update={"app_service_token": token_for(app_id)}
    )
    fanout = await _fanout(url, block_ms=30, maxlen=50)
    first = _item(1, app_id=app_id)
    first_id = await fanout.publish(app_id, first)
    future_id = f"{int(first_id.split('-')[0]) + 100000}-0"
    store = MemoryStore([])
    try:
        app = create_app(settings, with_lifespan=False)
        app.state.fanout = fanout
        app.state.store = store
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            response = await client.get(
                f"/internal/v1/apps/{app_id}/stream",
                headers={
                    "X-Edge-Service-Token": token_for(app_id),
                    "X-Linx-App-Id": app_id,
                    "Last-Event-ID": future_id,
                },
            )
        assert response.status_code == 400

        stream = event_stream(
            fanout,
            app_id,
            last_event_id=future_id,
            store=store,
            app_settings=settings,
        )
        try:
            gap = await _read_gap(stream)
            assert gap["reason"] == "trimmed"
            assert gap["last_id"] == future_id
            second = _item(2, app_id=app_id)
            second_id = await fanout.publish(app_id, second)
            received_id, data = await _read_event(stream)
            assert received_id == second_id
            assert data["payload"]["n"] == 2
        finally:
            await stream.aclose()
    finally:
        await fanout.close()


async def test_legacy_resume_filters_retained_before_small_buffer_limit():
    url = _redis_url()
    app_id = _app("legacybuf")
    settings = _settings(
        stream_resume_limit=10,
        stream_backfill_max_pages=5,
        stream_buffer_limit=3,
        stream_heartbeat_seconds=0.5,
    )
    fanout = await _fanout(url, block_ms=30, maxlen=100)
    items = [_item(n, app_id=app_id) for n in range(1, 13)]
    ids = [await fanout.publish(app_id, item) for item in items]
    store = MemoryStore([_row(app_id, item) for item in items])
    # 12 eventos retidos (> buffer_limit=3); somente 3 são posteriores ao
    # cursor legado (n=9). Os 9 anteriores devem ser filtrados antes do buffer.
    stream = event_stream(
        fanout,
        app_id,
        last_event_id=items[8].cursor,
        store=store,
        app_settings=settings,
    )
    try:
        received = []
        for _ in range(3):
            event_id, data = await _read_event(stream, timeout=2.0)
            received.append((event_id, data["payload"]["n"]))
        assert [n for _, n in received] == [10, 11, 12]
        assert [event_id for event_id, _ in received] == ids[9:]
        with pytest.raises(asyncio.TimeoutError):
            await _read_non_ping(stream, timeout=0.15)
    finally:
        await stream.aclose()
        await fanout.close()
