"""Testes da migração idempotente do schema de webhooks no tenant."""

from __future__ import annotations

import os
from uuid import uuid4

import asyncpg
import pytest

from telemetry_edge.schema import (
    ensure_webhook_schema,
    webhook_schema_sql,
)


class FakeConnection:
    def __init__(self) -> None:
        self.statements: list[str] = []

    async def execute(self, statement: str) -> None:
        self.statements.append(statement)


async def test_schema_statements_are_idempotent_and_cover_both_tables():
    conn = FakeConnection()

    await ensure_webhook_schema("postgresql://unused", connection=conn)
    await ensure_webhook_schema("postgresql://unused", connection=conn)

    assert len(conn.statements) == len(webhook_schema_sql()) * 2
    joined = "\n".join(conn.statements).lower()
    assert "create table if not exists webhook_endpoints" in joined
    assert "create table if not exists webhook_deliveries" in joined
    assert "create index if not exists webhook_endpoints_application" in joined
    assert (
        "create index if not exists webhook_deliveries_retry_pending" in joined
    )
    assert "drop table" not in joined
    assert "add column if not exists secret_key_id" in joined
    assert "add column if not exists previous_secret" in joined
    assert "add column if not exists replay_id" in joined
    assert "not valid" in joined
    assert conn.statements[0] == 'SET search_path TO "public"'


def test_schema_rejects_invalid_schema_name():
    with pytest.raises(ValueError):
        webhook_schema_sql('public"; DROP TABLE telemetry; --')


def _candidate_database_urls():
    for variable in (
        "TELEMETRY_TEST_DATABASE_URL",
        "TELEMETRY_STORE_URL",
        "DATABASE_URL",
    ):
        value = (os.getenv(variable) or "").strip()
        if value:
            yield value
    yield "postgresql://linx:ci-db-pass@localhost:55432/linx"
    yield "postgresql://linx:ci-db-pass@localhost:5432/linx"


async def _connect_candidate():
    for candidate in _candidate_database_urls():
        try:
            connection = await asyncpg.connect(candidate, timeout=3)
        except Exception:
            continue
        return candidate, connection
    return None, None


async def test_upgrade_from_previous_schema_keeps_data_and_adds_webhooks():
    dsn, admin = await _connect_candidate()
    if admin is None:
        pytest.skip("Postgres indisponível para o teste de upgrade de schema")

    schema = f"tenant_upgrade_{uuid4().hex[:10]}"
    try:
        await admin.execute(f'CREATE SCHEMA "{schema}"')
        tenant_conn = await asyncpg.connect(
            dsn, server_settings={"search_path": schema}, timeout=3
        )
        try:
            # Schema anterior (antes dos webhooks): só telemetry/rules.
            await tenant_conn.execute("""
                CREATE TABLE telemetry (
                    time TIMESTAMPTZ NOT NULL,
                    dev_eui TEXT NOT NULL,
                    payload JSONB NOT NULL,
                    rssi INT,
                    snr FLOAT,
                    app_id TEXT,
                    event_type TEXT NOT NULL
                )
                """)
            await tenant_conn.execute(
                "INSERT INTO telemetry "
                "(time, dev_eui, payload, app_id, event_type) VALUES "
                "('2026-12-12T10:00:00Z', 'aabbcc', '{}'::jsonb, "
                "'app-1', 'up')"
            )

            await ensure_webhook_schema(
                dsn, schema=schema, connection=tenant_conn
            )
            await ensure_webhook_schema(
                dsn, schema=schema, connection=tenant_conn
            )

            tables = {
                row["tablename"]
                for row in await tenant_conn.fetch(
                    "SELECT tablename FROM pg_tables " "WHERE schemaname = $1",
                    schema,
                )
            }
            assert {
                "telemetry",
                "webhook_endpoints",
                "webhook_deliveries",
            } <= tables
            indexes = {
                row["indexname"]
                for row in await tenant_conn.fetch(
                    "SELECT indexname FROM pg_indexes "
                    "WHERE schemaname = $1",
                    schema,
                )
            }
            assert "webhook_deliveries_retry_pending_idx" in indexes
            assert (
                await tenant_conn.fetchval("SELECT count(*) FROM telemetry")
                == 1
            )
        finally:
            await tenant_conn.close()
    finally:
        await admin.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        await admin.close()
