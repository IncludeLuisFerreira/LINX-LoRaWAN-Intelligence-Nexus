"""Testes do fan-out por aplicação (G3) contra Redis real."""

from __future__ import annotations

import asyncio
import os
from datetime import datetime, timezone
from uuid import uuid4

import pytest
import redis.asyncio as redis_asyncio

from telemetry_edge.fanout import (
    Fanout,
    board_queue,
    stream_channel,
    webhook_queue,
)
from telemetry_edge.models import TelemetryItem

REDIS_URL = os.environ.get("EXT_REDIS_URL", "redis://localhost:55439/7")


def _item(dev_eui: str = "aabbcc") -> TelemetryItem:
    return TelemetryItem(
        dev_eui=dev_eui,
        event_type="up",
        payload={"temperature": 21.0},
        timestamp=datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc),
        rssi=-41,
        snr=9.0,
    )


@pytest.fixture
async def fanout():
    client = redis_asyncio.Redis.from_url(REDIS_URL, decode_responses=True)
    await client.flushdb()
    instance = Fanout(REDIS_URL, client=client)
    try:
        yield instance
    finally:
        await instance.close()


async def test_publish_reaches_subscriber_same_app(fanout):
    app_id = f"app-{uuid4().hex[:8]}"
    stream = fanout.subscribe(app_id)
    task = asyncio.create_task(anext(stream))
    await asyncio.sleep(0.1)

    receivers = await fanout.publish(app_id, _item())
    received = await asyncio.wait_for(task, timeout=2.0)
    await stream.aclose()

    assert receivers >= 1
    assert received.dev_eui == "aabbcc"
    assert received.payload == {"temperature": 21.0}
    assert received.rssi == -41


async def test_publish_not_reaches_other_app(fanout):
    app_a = f"app-a-{uuid4().hex[:8]}"
    app_b = f"app-b-{uuid4().hex[:8]}"
    stream = fanout.subscribe(app_a)
    task = asyncio.create_task(anext(stream))
    await asyncio.sleep(0.1)

    await fanout.publish(app_b, _item(dev_eui="other"))

    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(task, timeout=0.6)
    await stream.aclose()


async def test_webhook_enqueue_isolated_by_app(fanout):
    app_a = f"app-a-{uuid4().hex[:8]}"
    app_b = f"app-b-{uuid4().hex[:8]}"

    await fanout.publish(app_a, _item())

    assert await fanout.dequeue_webhook(app_a) is not None
    assert await fanout.dequeue_webhook(app_b) is None
    assert await fanout.client.llen(webhook_queue(app_b)) == 0
    assert stream_channel(app_a) != stream_channel(app_b)


async def test_board_enqueue_isolated_by_app(fanout):
    app_a = f"app-a-{uuid4().hex[:8]}"
    app_b = f"app-b-{uuid4().hex[:8]}"

    await fanout.publish(app_a, _item())

    assert await fanout.dequeue_board(app_a) is not None
    assert await fanout.dequeue_board(app_b) is None
    assert await fanout.client.llen(board_queue(app_b)) == 0
