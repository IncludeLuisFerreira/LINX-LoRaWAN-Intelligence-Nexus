"""Wiring do lifespan do telemetry-edge após remoção do outbound."""

from __future__ import annotations

import asyncio

from fastapi import FastAPI

from telemetry_edge import main
from telemetry_edge.config import Settings


class _FakeStore:
    def __init__(self, *args, **kwargs):
        pass

    async def connect(self):
        pass

    async def init_schema(self):
        pass

    async def close(self):
        pass


class _FakeFanout:
    def __init__(self, *args, **kwargs):
        self.client = object()

    async def connect(self):
        pass

    async def publish(self, app_id, item):
        return 0

    async def close(self):
        pass


class _FakeRepository:
    def __init__(self, *args, **kwargs):
        pass

    async def connect(self):
        pass

    async def close(self):
        pass


class _FakeDeliveryService:
    def __init__(self, *args, **kwargs):
        pass

    async def close(self):
        pass


class _FakeRetryQueue:
    def __init__(self, *args, **kwargs):
        pass


class _FakeDispatcher:
    def __init__(self, *args, **kwargs):
        pass


class _FakeWorker:
    def __init__(self, *args, **kwargs):
        pass

    async def run(self):
        await asyncio.Event().wait()


class _FakeRetryExecutor:
    def __init__(self, *args, **kwargs):
        pass

    async def run(self):
        await asyncio.Event().wait()


class _FakeConsumer:
    def __init__(self, *args, **kwargs):
        pass

    def start(self, loop=None):
        pass

    def stop(self):
        pass


def test_settings_have_no_board_or_encryption_fields():
    fields = set(Settings.model_fields)
    assert "linx_encryption_key" not in fields
    assert not any(name.startswith("board_") for name in fields)


async def test_lifespan_does_not_start_board_workers(monkeypatch):
    monkeypatch.setattr(main, "TelemetryStore", _FakeStore)
    monkeypatch.setattr(main, "Fanout", _FakeFanout)
    monkeypatch.setattr(main, "SqlAlchemyWebhookRepository", _FakeRepository)
    monkeypatch.setattr(main, "WebhookDeliveryService", _FakeDeliveryService)
    monkeypatch.setattr(main, "RedisRetryQueue", _FakeRetryQueue)
    monkeypatch.setattr(main, "WebhookDispatcher", _FakeDispatcher)
    monkeypatch.setattr(main, "WebhookWorker", _FakeWorker)
    monkeypatch.setattr(main, "WebhookRetryExecutor", _FakeRetryExecutor)
    monkeypatch.setattr(main, "TelemetryConsumer", _FakeConsumer)

    app = FastAPI()
    async with main.lifespan(app):
        task_names = {task.get_name() for task in asyncio.all_tasks()}
        assert "telemetry-edge-webhooks" in task_names
        assert "telemetry-edge-webhook-retries" in task_names
        assert not any(
            "board" in name for name in task_names
        ), f"tasks de board ainda ativas: {task_names}"
        assert not hasattr(app.state, "board_worker")
        assert not hasattr(app.state, "board_retry_executor")
