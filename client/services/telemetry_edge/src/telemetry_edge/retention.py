"""Retenção/compressão do tenant e purge de ``webhook_deliveries`` (#449).

Duas responsabilidades independentes convivem neste módulo:

* ``RetentionPlanSync`` mantém o plano whitelisted do tenant, sincronizado
  periodicamente com o ``control_api`` (erro preserva o último plano aplicado).
* ``RetentionWorker``, iniciado no lifespan do edge, aplica as policies do
  TimescaleDB via ``alter_job`` idempotente e purga entregas terminais antigas
  em lotes, sob ``pg_try_advisory_lock`` numa conexão dedicada ao ciclo.

O purge só remove ``success``/``dead``; ``pending``/``failed`` e qualquer
retry com ``next_attempt_at`` futuro são preservados.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Awaitable, Callable
from urllib.parse import quote

import asyncpg
import httpx
from linx_shared.retention_plan import (
    RetentionPolicy,
    normalize_plan,
    policy_for_plan,
)

from telemetry_edge.config import ConsumerSettings
from telemetry_edge.schema import ensure_retention_policy
from telemetry_edge.store import validate_schema

logger = logging.getLogger(__name__)

EDGE_SERVICE_TOKEN_HEADER = "X-Edge-Service-Token"
APP_ID_HEADER = "X-Linx-App-Id"
RETENTION_POLICY_PATH = "/internal/v1/applications/{app_id}/retention-policy"
LOCK_NAMESPACE = "linx:webhook-purge"
PURGEABLE_STATUSES = ("success", "dead")
DEFAULT_SYNC_INTERVAL_SECONDS = 60.0
DEFAULT_PURGE_INTERVAL_SECONDS = 3600.0
DEFAULT_PURGE_BATCH_SIZE = 500


class RetentionPlanSync:
    """Cache do plano de retenção resolvido no control_api."""

    def __init__(
        self,
        app_settings: ConsumerSettings,
        *,
        client: httpx.AsyncClient | None = None,
        clock: Callable[[], float] = time.monotonic,
        interval_seconds: float | None = None,
        timeout_seconds: float | None = None,
    ) -> None:
        self._settings = app_settings
        self._client = client
        self._owns_client = client is None
        self._clock = clock
        self._interval = float(
            interval_seconds
            if interval_seconds is not None
            else app_settings.retention_policy_sync_interval_seconds
        )
        self._timeout = float(
            timeout_seconds
            if timeout_seconds is not None
            else app_settings.retention_policy_sync_timeout_seconds
        )
        self._next_refresh_at: float | None = None
        configured = (app_settings.tenant_plan or "").strip()
        self._plan = normalize_plan(configured)
        if configured and self._plan is None:
            logger.warning(
                "TENANT_PLAN desconhecido (%s); usando fallback conservador",
                configured,
            )

    @property
    def plan(self) -> str | None:
        return self._plan

    def _url(self) -> str:
        base = self._settings.control_api_url.rstrip("/")
        path = RETENTION_POLICY_PATH.format(
            app_id=quote(self._settings.app_id, safe="")
        )
        return f"{base}{path}"

    def _headers(self) -> dict[str, str]:
        return {
            EDGE_SERVICE_TOKEN_HEADER: self._settings.app_service_token,
            APP_ID_HEADER: self._settings.app_id,
        }

    def _http_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self._timeout)
        return self._client

    async def close(self) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None

    async def _fetch_plan(self) -> str | None:
        client = self._http_client()
        response = await client.get(self._url(), headers=self._headers())
        if response.status_code != 200:
            raise ValueError(
                f"retention policy sync returned {response.status_code}"
            )
        payload = response.json()
        if not isinstance(payload, dict):
            raise ValueError("retention policy payload must be an object")
        raw = payload.get("plan")
        if raw is not None and not isinstance(raw, str):
            raise ValueError("retention policy plan must be str|null")
        normalized = normalize_plan(raw)
        if raw and normalized is None:
            logger.warning(
                "plano de retenção desconhecido recebido (%s); "
                "usando fallback conservador",
                raw,
            )
        return normalized

    def effective_policy(self) -> RetentionPolicy:
        fallback = RetentionPolicy(
            telemetry_retention_days=max(
                1, int(self._settings.retention_default_telemetry_days)
            ),
            telemetry_compression_days=max(
                1, int(self._settings.retention_default_compression_days)
            ),
            webhook_delivery_retention_days=max(
                1,
                int(self._settings.retention_default_webhook_delivery_days),
            ),
        )
        return policy_for_plan(self._plan, fallback=fallback)

    async def refresh(self, *, force: bool = False) -> bool:
        """Sincroniza o plano; em erro mantém o último plano aplicado."""
        if not self._settings.retention_policy_sync_enabled:
            return False
        now = self._clock()
        if (
            not force
            and self._next_refresh_at is not None
            and now < self._next_refresh_at
        ):
            return False
        try:
            plan = await self._fetch_plan()
        except Exception as exc:  # noqa: BLE001
            self._next_refresh_at = self._clock() + self._interval
            logger.warning(
                "falha ao sincronizar plano de retenção; mantendo último "
                "plano aplicado (%s): %s",
                self._plan,
                type(exc).__name__,
            )
            return False
        self._plan = plan
        self._next_refresh_at = self._clock() + self._interval
        return True

    async def run(self) -> None:
        """Task de sincronização periódica do plano."""
        try:
            while True:
                await self.refresh()
                target = self._next_refresh_at
                delay = (
                    self._interval
                    if target is None
                    else max(0.0, target - self._clock())
                )
                await asyncio.sleep(delay)
        finally:
            await self.close()


async def purge_expired_webhook_deliveries(
    connection: asyncpg.Connection,
    *,
    schema: str,
    retention_days: int,
    batch_size: int = DEFAULT_PURGE_BATCH_SIZE,
) -> int:
    """Remove em lotes entregas terminais expiradas; preserva retries."""
    validated = validate_schema(schema)
    days = max(1, int(retention_days))
    size = max(1, int(batch_size))
    total = 0
    while True:
        rows = await connection.fetch(
            f"""
            DELETE FROM "{validated}".webhook_deliveries
            WHERE id IN (
                SELECT id
                FROM "{validated}".webhook_deliveries
                WHERE status = ANY($1::text[])
                  AND created_at < now() - make_interval(days => $2)
                  AND (
                      next_attempt_at IS NULL
                      OR next_attempt_at <= now()
                  )
                ORDER BY id
                LIMIT $3
            )
            RETURNING id
            """,
            list(PURGEABLE_STATUSES),
            days,
            size,
        )
        deleted = len(rows)
        total += deleted
        if deleted < size:
            return total


class RetentionWorker:
    """Ciclo de aplicação de policies + purge no banco do tenant."""

    def __init__(
        self,
        app_settings: ConsumerSettings,
        dsn: str,
        *,
        schema: str = "public",
        plan_sync: RetentionPlanSync | None = None,
        connection_factory: Callable[[str], Awaitable[Any]] = asyncpg.connect,
        interval_seconds: float | None = None,
    ) -> None:
        self._settings = app_settings
        self._dsn = dsn
        self._schema = validate_schema(schema)
        self._plan_sync = plan_sync or RetentionPlanSync(app_settings)
        self._connect = connection_factory
        self._interval = float(
            interval_seconds
            if interval_seconds is not None
            else app_settings.webhook_purge_interval_seconds
        )

    @property
    def plan_sync(self) -> RetentionPlanSync:
        return self._plan_sync

    async def _try_lock(self, connection: asyncpg.Connection) -> bool:
        locked = await connection.fetchval(
            """
            SELECT pg_try_advisory_lock(
                hashtext(current_database() || ':' || $1)
            )
            """,
            LOCK_NAMESPACE,
        )
        return bool(locked)

    async def _unlock(self, connection: asyncpg.Connection) -> None:
        await connection.execute(
            """
            SELECT pg_advisory_unlock(
                hashtext(current_database() || ':' || $1)
            )
            """,
            LOCK_NAMESPACE,
        )

    async def run_once(self, *, purge: bool = True) -> int:
        """Executa um ciclo sob lock dedicado; devolve entregas removidas."""
        connection = await self._connect(self._dsn)
        locked = False
        try:
            locked = await self._try_lock(connection)
            if not locked:
                return 0
            policy = self._plan_sync.effective_policy()
            await ensure_retention_policy(
                connection,
                schema=self._schema,
                retention_days=policy.telemetry_retention_days,
                compression_days=policy.telemetry_compression_days,
            )
            if not purge or not self._settings.webhook_purge_enabled:
                return 0
            return await purge_expired_webhook_deliveries(
                connection,
                schema=self._schema,
                retention_days=policy.webhook_delivery_retention_days,
                batch_size=self._settings.webhook_purge_batch_size,
            )
        finally:
            try:
                if locked:
                    await self._unlock(connection)
            finally:
                close = getattr(connection, "close", None)
                if callable(close):
                    await close()

    async def run(self) -> None:
        """Loop cancelável iniciado no lifespan do telemetry_edge.

        Acorda no menor intervalo entre purge e sync do plano, para aplicar
        mudanças de plano sem esperar a janela longa de purge.
        """
        sync_interval = float(
            self._settings.retention_policy_sync_interval_seconds
        )
        step = (
            min(self._interval, sync_interval)
            if self._settings.retention_policy_sync_enabled
            and sync_interval > 0
            else self._interval
        )
        next_purge_at = time.monotonic()
        while True:
            now = time.monotonic()
            purge_now = now >= next_purge_at
            try:
                await self.run_once(purge=purge_now)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                logger.exception("falha no ciclo de retenção/purge")
            if purge_now:
                next_purge_at = time.monotonic() + self._interval
            await asyncio.sleep(max(0.01, step))
