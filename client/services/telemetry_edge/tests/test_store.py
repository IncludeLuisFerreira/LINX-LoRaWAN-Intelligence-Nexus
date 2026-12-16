"""Testes de consulta SQL do store de leitura do tenant."""

from __future__ import annotations

from datetime import datetime, timezone

from telemetry_edge.store import TelemetryStore


class _FakeConnection:
    def __init__(self):
        self.query: str | None = None
        self.args: tuple | None = None

    async def fetch(self, query: str, *args):
        self.query = query
        self.args = args
        return []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False


class _FakePool:
    def __init__(self):
        self.connection = _FakeConnection()

    def acquire(self):
        return self.connection


async def test_cursor_tie_breaker_matches_order_by_direction():
    store = TelemetryStore("postgresql://tenant:pass@localhost:5432/tenantdb")
    pool = _FakePool()
    store._pool = pool  # type: ignore[assignment]
    cursor_time = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)

    await store.query(
        "app-a",
        limit=10,
        before="2026-12-12T12:00:00+00:00|a|up",
    )

    query = pool.connection.query
    assert query is not None
    assert "ORDER BY time DESC, dev_eui, event_type" in query
    # Com ORDER BY time DESC, dev_eui ASC, event_type ASC, a página seguinte
    # precisa de (dev_eui, event_type) > cursor no empate de timestamp.
    assert "AND (dev_eui, event_type) > ($6::text, $7::text)" in query
    assert "AND (dev_eui, event_type) < ($6::text, $7::text)" not in query
    args = pool.connection.args
    assert args is not None
    assert args[4] == cursor_time
    assert args[5] == "a"
    assert args[6] == "up"
