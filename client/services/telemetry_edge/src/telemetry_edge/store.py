"""Store de leitura de telemetria no TimescaleDB local do tenant.

O ``telemetry_consumer`` é o único escritor da tabela ``telemetry``. Este
store expõe apenas consulta; não há escrita nem criação de schema no edge.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any

import asyncpg

from telemetry_edge.models import parse_timestamp

_SCHEMA_RE = re.compile(r"^[a-z_][a-z0-9_]*$")
_DEFAULT_LIMIT = 100
_MAX_LIMIT = 1000


def validate_schema(schema: str) -> str:
    """Valida o nome do schema usado em SQL interpolado."""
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
    """Consulta de telemetria isolada por aplicação no banco do tenant."""

    def __init__(
        self,
        dsn: str,
        *,
        schema: str = "public",
        min_size: int = 1,
        max_size: int = 10,
    ) -> None:
        if not (dsn or "").strip():
            raise ValueError("store DSN é obrigatório")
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

    async def ping(self) -> bool:
        """Verifica a disponibilidade do banco local com ``SELECT 1``."""
        result = await self._require_pool().fetchval("SELECT 1")
        return result == 1

    async def query_ascending(
        self,
        app_id: str,
        *,
        after: str | None = None,
        until: str | None = None,
        limit: int = _DEFAULT_LIMIT,
    ) -> list[dict[str, Any]]:
        """Backfill paginado em ordem ascendente por cursor composto.

        ``after`` é exclusivo e ``until`` é inclusivo, ambos aceitando
        timestamp ISO puro ou ``time|dev_eui|event_type``. Com timestamp puro,
        ``after`` exclui o instante inteiro e ``until`` inclui o instante. A
        consulta filtra sempre por ``app_id`` e usa ``ORDER BY ... ASC LIMIT``
        para páginas sucessivas avançarem sem repetir/perder empates.
        """
        if not (app_id or "").strip():
            raise ValueError("app_id é obrigatório")
        limit = max(1, min(int(limit), _MAX_LIMIT))
        after_ts, after_dev, after_event = _parse_cursor(after)
        until_ts, until_dev, until_event = _parse_cursor(until)

        query = f"""
            SELECT time, app_id, dev_eui, payload, rssi, snr, event_type
            FROM "{self._schema}".telemetry
            WHERE app_id = $1
              AND (
                $2::timestamptz IS NULL
                OR time > $2::timestamptz
                OR (
                  time = $2::timestamptz
                  AND $3::text IS NOT NULL
                  AND $4::text IS NOT NULL
                  AND (dev_eui, event_type) > ($3::text, $4::text)
                )
              )
              AND (
                $5::timestamptz IS NULL
                OR time < $5::timestamptz
                OR (
                  time = $5::timestamptz
                  AND (
                    $6::text IS NULL
                    OR $7::text IS NULL
                    OR (dev_eui, event_type) <= ($6::text, $7::text)
                  )
                )
              )
            ORDER BY time ASC, dev_eui ASC, event_type ASC
            LIMIT $8
        """
        async with self._require_pool().acquire() as connection:
            rows = await connection.fetch(
                query,
                app_id,
                after_ts,
                after_dev,
                after_event,
                until_ts,
                until_dev,
                until_event,
                limit,
            )
        return [dict(row) for row in rows]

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
                  AND (dev_eui, event_type) > ($6::text, $7::text)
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
