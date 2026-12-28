"""Migração idempotente do schema de webhooks no banco do tenant.

``client/db/schema.sql`` só é executado pelo entrypoint do TimescaleDB em um
volume novo. Em bancos já existentes (volumes preservados em upgrades) as
tabelas de webhooks nunca seriam criadas; o edge aplica o DDL idempotente no
startup para garantir que a configuração/entrega funcione em qualquer tenant.
"""

from __future__ import annotations

import json
from collections.abc import Iterable

import asyncpg

from telemetry_edge.store import validate_schema

# Defaults equivalentes ao plano conservador e ao client/db/schema.sql.
DEFAULT_RETENTION_DAYS = 30
DEFAULT_COMPRESSION_DAYS = 7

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
    # Expansão online (expand/contract): colunas novas entram nullable/default
    # e são adicionadas uma a uma sem lock longo. Leitores antigos continuam
    # lendo ``secret``/colunas existentes; linhas legadas seguem legíveis até
    # o backfill lazy. Nenhum DROP destrutivo é executado no startup.
    """
    ALTER TABLE webhook_endpoints
        ADD COLUMN IF NOT EXISTS secret_version INTEGER NOT NULL DEFAULT 1
    """,
    """
    ALTER TABLE webhook_endpoints
        ADD COLUMN IF NOT EXISTS secret_key_id TEXT NULL
    """,
    """
    ALTER TABLE webhook_endpoints
        ADD COLUMN IF NOT EXISTS secret_provider TEXT NULL
    """,
    """
    ALTER TABLE webhook_endpoints
        ADD COLUMN IF NOT EXISTS previous_secret BYTEA NULL
    """,
    """
    ALTER TABLE webhook_endpoints
        ADD COLUMN IF NOT EXISTS previous_secret_key_id TEXT NULL
    """,
    """
    ALTER TABLE webhook_endpoints
        ADD COLUMN IF NOT EXISTS previous_secret_version INTEGER NULL
    """,
    """
    ALTER TABLE webhook_endpoints
        ADD COLUMN IF NOT EXISTS previous_secret_expires_at TIMESTAMPTZ NULL
    """,
    """
    DO $$
    BEGIN
        IF NOT EXISTS (
            SELECT 1 FROM pg_constraint
            WHERE conname = 'ck_webhook_endpoints_secret_version'
        ) THEN
            ALTER TABLE webhook_endpoints
                ADD CONSTRAINT ck_webhook_endpoints_secret_version
                CHECK (secret_version >= 1) NOT VALID;
        END IF;
    END $$;
    """,
    """
    DO $$
    BEGIN
        IF NOT EXISTS (
            SELECT 1 FROM pg_constraint
            WHERE conname = 'ck_webhook_endpoints_previous_window'
        ) THEN
            ALTER TABLE webhook_endpoints
                ADD CONSTRAINT ck_webhook_endpoints_previous_window
                CHECK (
                    previous_secret IS NULL
                    OR previous_secret_expires_at IS NOT NULL
                ) NOT VALID;
        END IF;
    END $$;
    """,
    """
    ALTER TABLE webhook_deliveries
        ADD COLUMN IF NOT EXISTS payload JSONB NULL
    """,
    """
    ALTER TABLE webhook_deliveries
        ADD COLUMN IF NOT EXISTS replay_id UUID NULL
    """,
    """
    ALTER TABLE webhook_deliveries
        ADD COLUMN IF NOT EXISTS replay_of_id BIGINT NULL
    """,
    """
    ALTER TABLE webhook_deliveries
        ADD COLUMN IF NOT EXISTS replay_idempotency_key TEXT NULL
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS
        webhook_deliveries_replay_idempotency_uidx
        ON webhook_deliveries
            (application_id, webhook_id, replay_idempotency_key)
        WHERE replay_idempotency_key IS NOT NULL
    """,
    """
    CREATE INDEX IF NOT EXISTS webhook_deliveries_replay_idx
        ON webhook_deliveries (application_id, webhook_id, replay_of_id)
    """,
    """
    DO $$
    BEGIN
        IF NOT EXISTS (
            SELECT 1 FROM pg_constraint
            WHERE conname = 'ck_webhook_deliveries_replay_ref'
        ) THEN
            ALTER TABLE webhook_deliveries
                ADD CONSTRAINT ck_webhook_deliveries_replay_ref
                CHECK (replay_id IS NOT NULL OR replay_of_id IS NULL)
                NOT VALID;
        END IF;
    END $$;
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


async def _ensure_timescale_policy(
    connection: asyncpg.Connection,
    schema: str,
    *,
    proc_name: str,
    config_key: str,
    days: int,
) -> int:
    """Garante uma única policy com os parâmetros desejados.

    Compara o intervalo configurado em ``timescaledb_information.jobs``; se
    divergir ajusta via ``alter_job`` (sem remover/recriar a policy ou a
    hypertable). Devolve o ``job_id`` da policy.
    """
    row = await connection.fetchrow(
        """
        SELECT job_id,
               config,
               ((config->>$3)::interval
                    = make_interval(days => $4)) AS matches
        FROM timescaledb_information.jobs
        WHERE proc_name = $1
          AND hypertable_schema = $2
          AND hypertable_name = 'telemetry'
        ORDER BY job_id
        LIMIT 1
        """,
        proc_name,
        schema,
        config_key,
        days,
    )
    hypertable = f'"{schema}".telemetry'
    if row is None:
        if proc_name == "policy_compression":
            await connection.execute(
                f"""
                SELECT add_compression_policy(
                    '{hypertable}',
                    compress_after => make_interval(days => $1),
                    if_not_exists => TRUE
                )
                """,
                days,
            )
        else:
            await connection.execute(
                f"""
                SELECT add_retention_policy(
                    '{hypertable}',
                    drop_after => make_interval(days => $1),
                    if_not_exists => TRUE
                )
                """,
                days,
            )
        job_id = await connection.fetchval(
            """
            SELECT job_id
            FROM timescaledb_information.jobs
            WHERE proc_name = $1
              AND hypertable_schema = $2
              AND hypertable_name = 'telemetry'
            ORDER BY job_id
            LIMIT 1
            """,
            proc_name,
            schema,
        )
        return int(job_id)

    if not row["matches"]:
        raw_config = row["config"]
        config = (
            json.loads(raw_config)
            if isinstance(raw_config, str)
            else dict(raw_config or {})
        )
        config[config_key] = f"{int(days)} days"
        await connection.execute(
            "SELECT alter_job($1, config => $2::jsonb)",
            row["job_id"],
            json.dumps(config),
        )
    return int(row["job_id"])


async def ensure_retention_policy(
    connection: asyncpg.Connection,
    *,
    schema: str = "public",
    retention_days: int = DEFAULT_RETENTION_DAYS,
    compression_days: int = DEFAULT_COMPRESSION_DAYS,
) -> tuple[int, int]:
    """Aplica compressão + policies de compressão/retenção idempotentemente.

    Mantém paridade com o DDL de ``client/db/schema.sql`` (volume novo) para
    bancos já existentes. Retorna ``(compression_job_id, retention_job_id)``.
    """
    validated = validate_schema(schema)
    if retention_days < 1:
        raise ValueError("retention_days deve ser >= 1")
    if compression_days < 1:
        raise ValueError("compression_days deve ser >= 1")
    # Funções do TimescaleDB vivem no schema da extensão (normalmente public).
    await connection.execute(f'SET search_path TO "{validated}", public')
    settings_rows = await connection.fetch(
        """
        SELECT attname,
               segmentby_column_index,
               orderby_column_index,
               orderby_asc
        FROM timescaledb_information.compression_settings
        WHERE hypertable_schema = $1
          AND hypertable_name = 'telemetry'
        """,
        validated,
    )
    segmentby = [
        row["attname"]
        for row in sorted(
            (
                row
                for row in settings_rows
                if row["segmentby_column_index"] is not None
            ),
            key=lambda row: row["segmentby_column_index"],
        )
    ]
    orderby = sorted(
        (
            row
            for row in settings_rows
            if row["orderby_column_index"] is not None
        ),
        key=lambda row: row["orderby_column_index"],
    )
    compression_matches = (
        segmentby == ["app_id", "dev_eui"]
        and len(orderby) == 1
        and orderby[0]["attname"] == "time"
        and (orderby[0]["orderby_asc"] is False)
    )
    if not compression_matches:
        # Em TimescaleDB 2.13 alterar a configuração com chunks já comprimidos
        # falha; reaplicar os mesmos parâmetros é no-op e deve ser evitado.
        await connection.execute(f"""
            ALTER TABLE "{validated}".telemetry SET (
                timescaledb.compress,
                timescaledb.compress_segmentby = 'app_id,dev_eui',
                timescaledb.compress_orderby = 'time DESC'
            )
            """)
    compression_job = await _ensure_timescale_policy(
        connection,
        validated,
        proc_name="policy_compression",
        config_key="compress_after",
        days=compression_days,
    )
    retention_job = await _ensure_timescale_policy(
        connection,
        validated,
        proc_name="policy_retention",
        config_key="drop_after",
        days=retention_days,
    )
    return compression_job, retention_job


async def apply_retention_policy(
    dsn: str,
    *,
    schema: str = "public",
    retention_days: int = DEFAULT_RETENTION_DAYS,
    compression_days: int = DEFAULT_COMPRESSION_DAYS,
) -> tuple[int, int]:
    """Abre conexão, aplica as políticas e fecha (uso pelo script)."""
    conn = await asyncpg.connect(dsn)
    try:
        return await ensure_retention_policy(
            conn,
            schema=schema,
            retention_days=retention_days,
            compression_days=compression_days,
        )
    finally:
        await conn.close()


# Rollback seguro (contract reverso): remove apenas objetos novos; as colunas
# novas são preservadas por serem ignoradas por leitores antigos, exceto
# quando explicitamente descartadas em uma janela de contract confirmada.
WEBHOOK_SCHEMA_CONTRACT_ROLLBACK: tuple[str, ...] = (
    "DROP INDEX IF EXISTS webhook_deliveries_replay_idempotency_uidx",
    "DROP INDEX IF EXISTS webhook_deliveries_replay_idx",
    """
    ALTER TABLE webhook_endpoints
        DROP CONSTRAINT IF EXISTS ck_webhook_endpoints_previous_window
    """,
    """
    ALTER TABLE webhook_endpoints
        DROP CONSTRAINT IF EXISTS ck_webhook_endpoints_secret_version
    """,
    """
    ALTER TABLE webhook_deliveries
        DROP CONSTRAINT IF EXISTS ck_webhook_deliveries_replay_ref
    """,
)


async def rollback_webhook_schema_expand(
    dsn: str,
    *,
    schema: str = "public",
    connection: asyncpg.Connection | None = None,
) -> None:
    """Desfaz constraints/índices novos sem tocar dados ou segredos."""
    validated = validate_schema(schema)
    statements = (
        f'SET search_path TO "{validated}"',
        *WEBHOOK_SCHEMA_CONTRACT_ROLLBACK,
    )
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
