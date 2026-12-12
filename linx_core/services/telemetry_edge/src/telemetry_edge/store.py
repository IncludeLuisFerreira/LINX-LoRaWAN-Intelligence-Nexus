"""Store central de telemetria em TimescaleDB (#367, G2)."""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime
from typing import Any

import asyncpg

from telemetry_edge.models import TelemetryItem, parse_timestamp

logger = logging.getLogger(__name__)

_SCHEMA_RE = re.compile(r"^[a-z_][a-z0-9_]*$")
_DEFAULT_LIMIT = 100
_MAX_LIMIT = 1000


def validate_schema(schema: str) -> str:
    """Valida o nome do schema usado em DDL interpolado."""
    if not _SCHEMA_RE.match(schema or ""):
        raise ValueError(f"schema inválido: {schema!r}")
    return schema


async def _init_connection(connection: asyncpg.Connection) -> None:
    await connection.set_type_codec(
        "jsonb",
        encoder=json.dumps,
        decoder=json.loads,
        schema="pg_catalog",
    )


class TelemetryStore:
    """Persistência central com dedup por evento e consulta isolada por app."""

    def __init__(
        self,
        dsn: str,
        *,
        schema: str = "public",
        min_size: int = 1,
        max_size: int = 10,
    ) -> None:
        if not (dsn or "").strip():
            raise ValueError("TELEMETRY_STORE_URL é obrigatório")
        self._dsn = dsn
        self._schema = validate_schema(schema)
        self._min_size = min_size
        self._max_size = max_size
        self._pool: asyncpg.Pool | None = None

    @property
    def schema(self) -> str:
        return self._schema

    async def connect(self) -> None:
        if self._pool is None:
            self._pool = await asyncpg.create_pool(
                dsn=self._dsn,
                min_size=self._min_size,
                max_size=self._max_size,
                init=_init_connection,
            )

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()
            self._pool = None

    def _require_pool(self) -> asyncpg.Pool:
        if self._pool is None:
            raise RuntimeError("TelemetryStore.connect() não foi chamado")
        return self._pool

    async def init_schema(self) -> None:
        """Cria schema, tabela, índices e hypertable de forma idempotente."""
        pool = self._require_pool()
        schema = self._schema
        async with pool.acquire() as connection:
            await connection.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')
            try:
                await connection.execute(
                    "CREATE EXTENSION IF NOT EXISTS timescaledb"
                )
            except asyncpg.PostgresError as exc:  # noqa: BLE001
                logger.warning(
                    "TimescaleDB indisponível; usando tabela comum: %s", exc
                )
            await connection.execute(
                f"""
                CREATE TABLE IF NOT EXISTS "{schema}".telemetry (
                    time TIMESTAMPTZ NOT NULL,
                    app_id TEXT NOT NULL,
                    dev_eui TEXT NOT NULL,
                    payload JSONB NOT NULL,
                    rssi INT,
                    snr FLOAT,
                    event_type TEXT NOT NULL
                )
                """
            )
            try:
                await connection.execute(
                    "SELECT create_hypertable("
                    f"'{schema}.telemetry', 'time', if_not_exists => TRUE)"
                )
            except asyncpg.PostgresError as exc:  # noqa: BLE001
                logger.warning(
                    "create_hypertable falhou para %s.telemetry: %s",
                    schema,
                    exc,
                )
            await connection.execute(
                f"""
                CREATE UNIQUE INDEX IF NOT EXISTS telemetry_dedup_idx
                    ON "{schema}".telemetry
                    (app_id, dev_eui, time, event_type)
                """
            )
            await connection.execute(
                f"""
                CREATE INDEX IF NOT EXISTS telemetry_app_dev_time_idx
                    ON "{schema}".telemetry (app_id, dev_eui, time DESC)
                """
            )
            await connection.execute(
                f"""
                CREATE INDEX IF NOT EXISTS telemetry_app_time_idx
                    ON "{schema}".telemetry (app_id, time DESC)
                """
            )

    async def write(self, app_id: str, item: TelemetryItem) -> bool:
        """Grava um item; retorna ``False`` quando é duplicata."""
        if not (app_id or "").strip():
            raise ValueError("app_id é obrigatório")
        query = f"""
            INSERT INTO "{self._schema}".telemetry
                (time, app_id, dev_eui, payload, rssi, snr, event_type)
            VALUES ($1, $2, $3, $4::jsonb, $5, $6, $7)
            ON CONFLICT (app_id, dev_eui, time, event_type) DO NOTHING
        """
        async with self._require_pool().acquire() as connection:
            status = await connection.execute(
                query,
                item.timestamp,
                app_id,
                item.dev_eui,
                item.payload,
                item.rssi,
                item.snr,
                item.event_type,
            )
        return status.endswith("0 1")

    async def query(
        self,
        app_id: str,
        *,
        dev_eui: str | None = None,
        from_: datetime | str | None = None,
        to: datetime | str | None = None,
        limit: int = _DEFAULT_LIMIT,
        before: str | None = None,
    ) -> list[dict[str, Any]]:
        """Consulta histórica filtrada por app, com cursor ``before``.

        ``before`` aceita timestamp ISO puro ou o token composto compatível
        com o ``telemetry_consumer`` (``time|dev_eui|event_type``), evitando
        descartar eventos com o mesmo timestamp na paginação.
        """
        if not (app_id or "").strip():
            raise ValueError("app_id é obrigatório")
        limit = max(1, min(int(limit), _MAX_LIMIT))
        from_ts = parse_timestamp(from_) if from_ is not None else None
        to_ts = parse_timestamp(to) if to is not None else None
        cursor_time, cursor_dev, cursor_event = _parse_cursor(before)

        query = f"""
            SELECT time, app_id, dev_eui, payload, rssi, snr, event_type
            FROM "{self._schema}".telemetry
            WHERE app_id = $1
              AND ($2::text IS NULL OR dev_eui = $2)
              AND ($3::timestamptz IS NULL OR time >= $3::timestamptz)
              AND ($4::timestamptz IS NULL OR time <= $4::timestamptz)
              AND (
                $5::timestamptz IS NULL
                OR time < $5::timestamptz
                OR (
                  time = $5::timestamptz
                  AND $6::text IS NOT NULL
                  AND (dev_eui, event_type) < ($6::text, $7::text)
                )
              )
            ORDER BY time DESC, dev_eui, event_type
            LIMIT $8
        """
        async with self._require_pool().acquire() as connection:
            rows = await connection.fetch(
                query,
                app_id,
                dev_eui,
                from_ts,
                to_ts,
                cursor_time,
                cursor_dev,
                cursor_event,
                limit,
            )
        return [dict(row) for row in rows]


def _parse_cursor(
    value: str | None,
) -> tuple[datetime | None, str | None, str | None]:
    if value is None:
        return None, None, None
    parts = value.split("|")
    if len(parts) == 1:
        time_part, dev_eui, event_type = parts[0], None, None
    elif len(parts) == 3:
        time_part, dev_eui, event_type = parts
    else:
        raise ValueError(f"cursor inválido: {value!r}")
    return parse_timestamp(time_part), dev_eui, event_type
