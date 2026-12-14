"""Entregas idempotentes e retry das integrações de board (#TBD)."""

import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from telemetry_edge.board_delivery import BoardDeliveryService
from telemetry_edge.board_retry import BoardRetryEntry, RedisBoardRetryQueue
from telemetry_edge.boards.base import BoardSendResult

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)


class FakeRepo:
    def __init__(self):
        self.records = {}

    async def find(self, integration_id, event_id):
        return self.records.get((integration_id, event_id))

    async def save(self, record):
        self.records[(record.integration_id, record.event_id)] = record
        return record


async def test_retry_sets_backoff_and_increments_attempts():
    repo = FakeRepo()
    service = BoardDeliveryService(repo, now_factory=lambda: NOW)
    rec = await service.begin(uuid4(), uuid4(), uuid4(), "up")
    failed = await service.finish(
        rec, BoardSendResult("retry", 500, "HTTP 500")
    )

    assert failed.status == "failed"
    assert failed.attempts == 1
    assert failed.last_status_code == 500
    assert failed.next_attempt_at == NOW + timedelta(seconds=5)


async def test_success_is_terminal_and_completed():
    repo = FakeRepo()
    service = BoardDeliveryService(repo, now_factory=lambda: NOW)
    rec = await service.begin(uuid4(), uuid4(), uuid4(), "up")
    done = await service.finish(rec, BoardSendResult("success", 200))

    assert done.status == "success"
    assert done.completed_at == NOW
    assert done.next_attempt_at is None


async def test_dead_is_terminal():
    repo = FakeRepo()
    service = BoardDeliveryService(repo, now_factory=lambda: NOW)
    rec = await service.begin(uuid4(), uuid4(), uuid4(), "up")
    dead = await service.finish(rec, BoardSendResult("dead", 401, "HTTP 401"))
    again = await service.finish(dead, BoardSendResult("retry", 500, "x"))

    assert again.status == "dead"
    assert again.attempts == 1


async def test_max_attempts_becomes_dead():
    repo = FakeRepo()
    service = BoardDeliveryService(
        repo, max_attempts=2, now_factory=lambda: NOW
    )
    rec = await service.begin(uuid4(), uuid4(), uuid4(), "up")
    rec = await service.finish(rec, BoardSendResult("retry", 500, "x"))
    rec = await service.finish(rec, BoardSendResult("retry", 500, "x"))

    assert rec.status == "dead"
    assert rec.next_attempt_at is None


async def test_backoff_index_caps_at_last_value():
    repo = FakeRepo()
    service = BoardDeliveryService(
        repo, max_attempts=10, now_factory=lambda: NOW
    )
    rec = await service.begin(uuid4(), uuid4(), uuid4(), "up")
    for _ in range(9):
        rec = await service.finish(rec, BoardSendResult("retry", 500, "x"))

    assert rec.status == "failed"
    assert rec.attempts == 9


def test_retry_entry_roundtrip():
    entry = BoardRetryEntry(
        integration_id=uuid4(),
        application_id=uuid4(),
        device_name="aabbcc",
        events=[{"event_id": str(uuid4()), "outbound": {"values": {"v": 1}}}],
        next_attempt_at=NOW,
        attempts=1,
    )

    assert RedisBoardRetryQueue.from_json(entry.to_json()) == entry


def test_retry_entry_serializes_uuids_as_strings():
    entry = BoardRetryEntry(uuid4(), uuid4(), "aabbcc", [], NOW)
    data = json.loads(entry.to_json())

    assert data["integration_id"] == str(entry.integration_id)
    assert data["application_id"] == str(entry.application_id)
    assert data["next_attempt_at"].startswith("2026-12-13T12:00:00")
