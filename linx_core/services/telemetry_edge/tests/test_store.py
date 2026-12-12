"""Testes do store central e dedup (G2) contra TimescaleDB real."""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from telemetry_edge.models import TelemetryItem
from telemetry_edge.store import TelemetryStore

STORE_URL = os.environ.get(
    "TELEMETRY_STORE_URL",
    "postgresql://tenant:tenantpass@localhost:55442/telemetry",
)


def _item(dev_eui: str = "aabbcc", minute: int = 0, **overrides):
    values = {
        "dev_eui": dev_eui,
        "event_type": "up",
        "payload": {"temperature": 20.0 + minute},
        "timestamp": datetime(
            2026, 12, 12, 12, minute, tzinfo=timezone.utc
        ),
        "rssi": -40,
        "snr": 8.0,
    }
    values.update(overrides)
    return TelemetryItem(**values)


@pytest.fixture
async def store():
    schema = f"telemetry_test_{uuid4().hex[:12]}"
    instance = TelemetryStore(STORE_URL, schema=schema)
    await instance.connect()
    await instance.init_schema()
    try:
        yield instance
    finally:
        pool = instance._require_pool()
        async with pool.acquire() as connection:
            await connection.execute(f'DROP SCHEMA "{schema}" CASCADE')
        await instance.close()


async def test_write_and_query(store):
    item = _item()
    assert await store.write("app-1", item) is True

    rows = await store.query("app-1", dev_eui="aabbcc", limit=10)

    assert len(rows) == 1
    assert rows[0]["app_id"] == "app-1"
    assert rows[0]["dev_eui"] == "aabbcc"
    assert rows[0]["event_type"] == "up"
    assert rows[0]["payload"] == {"temperature": 20.0}
    assert rows[0]["rssi"] == -40
    assert rows[0]["snr"] == 8.0


async def test_dedup_on_redelivery(store):
    item = _item()

    assert await store.write("app-1", item) is True
    assert await store.write("app-1", item) is False

    rows = await store.query("app-1", limit=10)
    assert len(rows) == 1


async def test_dedup_keeps_distinct_event_types(store):
    assert await store.write("app-1", _item(event_type="up")) is True
    assert await store.write("app-1", _item(event_type="join")) is True

    rows = await store.query("app-1", limit=10)
    assert len(rows) == 2


async def test_query_isolated_by_app(store):
    await store.write("app-1", _item(dev_eui="dev-1"))
    await store.write("app-2", _item(dev_eui="dev-2"))

    rows_app_1 = await store.query("app-1", limit=10)
    rows_app_2 = await store.query("app-2", limit=10)

    assert [row["dev_eui"] for row in rows_app_1] == ["dev-1"]
    assert [row["dev_eui"] for row in rows_app_2] == ["dev-2"]


async def test_query_time_window_and_cursor(store):
    for minute in range(3):
        await store.write("app-1", _item(minute=minute))

    window = await store.query(
        "app-1",
        from_=datetime(2026, 12, 12, 12, 1, tzinfo=timezone.utc),
        to=datetime(2026, 12, 12, 12, 2, tzinfo=timezone.utc),
        limit=10,
    )
    assert [row["time"].minute for row in window] == [2, 1]

    page = await store.query("app-1", limit=2)
    assert len(page) == 2
    cursor_time = page[-1]["time"].isoformat()
    rest = await store.query(
        "app-1",
        limit=10,
        before=f"{cursor_time}|{page[-1]['dev_eui']}|"
        f"{page[-1]['event_type']}",
    )
    assert [row["time"].minute for row in rest] == [0]
