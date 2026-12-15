"""Migração idempotente do schema de webhooks no banco do tenant.

``client/db/schema.sql`` só é executado pelo entrypoint do TimescaleDB em um
volume novo. Em bancos já existentes (volumes preservados em upgrades) as
tabelas de webhooks nunca seriam criadas; o edge aplica o DDL idempotente no
startup para garantir que a configuração/entrega funcione em qualquer tenant.
"""

from __future__ import annotations

from collections.abc import Iterable

import asyncpg

from telemetry_edge.store import validate_schema

WEBHOOK_SCHEMA_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS webhook_endpoints (
        id UUID PRIMARY KEY,
        application_id UUID NOT NULL,
        credential_id UUID NULL,
        url TEXT NOT NULL,
        secret BYTEA NOT NULL,
        events JSONB NOT NULL DEFAULT '["up"]'::jsonb,
        enabled BOOLEAN NOT NULL DEFAULT TRUE,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS webhook_endpoints_application_enabled_idx
        ON webhook_endpoints (application_id, enabled)
    """,
    """
    CREATE TABLE IF NOT EXISTS webhook_deliveries (
        id BIGSERIAL PRIMARY KEY,
        webhook_id UUID NOT NULL,
        application_id UUID NOT NULL,
        event_id UUID NOT NULL,
        event_type VARCHAR(32) NOT NULL,
        status VARCHAR(16) NOT NULL,
        attempts SMALLINT NOT NULL DEFAULT 0,
        last_status_code INTEGER NULL,
        last_error TEXT NULL,
        next_attempt_at TIMESTAMPTZ NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        completed_at TIMESTAMPTZ NULL
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS webhook_deliveries_webhook_created_idx
        ON webhook_deliveries (webhook_id, created_at DESC)
    """,
    """
    CREATE INDEX IF NOT EXISTS webhook_deliveries_application_created_idx
        ON webhook_deliveries (application_id, created_at DESC)
    """,
    """
    CREATE INDEX IF NOT EXISTS webhook_deliveries_retry_pending_idx
        ON webhook_deliveries (next_attempt_at)
        WHERE status IN ('pending', 'failed')
    """,
)


def webhook_schema_sql(schema: str = "public") -> tuple[str, ...]:
    """Devolve os comandos para aplicar no ``schema`` validado."""
    validated = validate_schema(schema)
    return (f'SET search_path TO "{validated}"', *WEBHOOK_SCHEMA_STATEMENTS)


async def ensure_webhook_schema(
    dsn: str,
    *,
    schema: str = "public",
    connection: asyncpg.Connection | None = None,
) -> None:
    """Aplica o DDL idempotente das tabelas de webhooks do tenant."""
    statements: Iterable[str] = webhook_schema_sql(schema)
    if connection is not None:
        for statement in statements:
            await connection.execute(statement)
        return
    conn = await asyncpg.connect(dsn)
    try:
        for statement in statements:
            await conn.execute(statement)
    finally:
        await conn.close()
