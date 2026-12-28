"""Entrypoint HTTP do telemetry_edge do tenant.

O serviço lê o TimescaleDB local da aplicação (o ``telemetry_consumer`` é o
único escritor da tabela ``telemetry``). Consome a fila própria do tenant no
RabbitMQ apenas para fan-out ao vivo (SSE/webhooks) sem gravar no store. Os
webhooks são persistidos no mesmo banco local do tenant. Expõe histórico,
SSE e tickets em ``/internal/v1`` e
``/api/v1/ext/v1``, além de ``/healthz`` e ``/readyz``.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from telemetry_edge import config as config_module
from telemetry_edge.config import ConsumerSettings
from telemetry_edge.consumer import TelemetryConsumer
from telemetry_edge.credential_cache import CredentialCache
from telemetry_edge.external_telemetry import (
    router as external_telemetry_router,
)
from telemetry_edge.fanout import Fanout
from telemetry_edge.history import router as history_router
from telemetry_edge.schema import ensure_webhook_schema
from telemetry_edge.store import TelemetryStore
from telemetry_edge.stream import router as stream_router
from telemetry_edge.webhook_admin import (
    SqlAlchemyWebhookAdminRepository,
)
from telemetry_edge.webhook_admin import router as webhook_admin_router
from telemetry_edge.webhook_delivery import WebhookDeliveryService
from telemetry_edge.webhook_dispatch import (
    SqlAlchemyWebhookRepository,
    WebhookDispatcher,
    WebhookWorker,
)
from telemetry_edge.webhook_retry import (
    RedisRetryQueue,
    WebhookRetryExecutor,
)

logger = logging.getLogger(__name__)

# Prefixo interno usado pelo integration-edge (proxy) e alias público direto.
INTERNAL_PREFIX = "/internal/v1"
EXTERNAL_PREFIX = "/api/v1/ext/v1"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    app_settings: ConsumerSettings = (
        getattr(app.state, "settings", None) or config_module.settings
    )
    store = TelemetryStore(
        app_settings.store_dsn,
        schema=app_settings.store_schema,
        min_size=app_settings.store_min_size,
        max_size=app_settings.store_max_size,
    )
    fanout = Fanout(
        app_settings.ext_redis_url,
        block_ms=app_settings.stream_block_ms,
        max_connections=app_settings.stream_max_connections,
        maxlen=app_settings.stream_maxlen,
    )
    webhook_repository = SqlAlchemyWebhookRepository(app_settings.store_dsn)
    webhook_admin_repository = SqlAlchemyWebhookAdminRepository(
        app_settings.store_dsn
    )
    await store.connect()
    await ensure_webhook_schema(
        app_settings.store_dsn, schema=app_settings.store_schema
    )
    await fanout.connect()
    await webhook_repository.connect()
    await webhook_admin_repository.connect()

    async def handle(app_id: str, item) -> None:
        # O telemetry_consumer é o único escritor da tabela `telemetry`.
        # O edge do tenant apenas difunde o evento ao vivo.
        await fanout.publish(app_id, item)

    delivery_service = WebhookDeliveryService(
        webhook_repository,
        timeout=app_settings.webhook_http_timeout_seconds,
    )
    retry_queue = RedisRetryQueue(getattr(fanout, "client", None))
    dispatcher = WebhookDispatcher(
        webhook_repository,
        delivery_service,
        retry_queue=retry_queue,
    )
    webhook_worker = WebhookWorker(
        fanout,
        dispatcher,
        batch_size=app_settings.webhook_worker_batch_size,
        poll_interval=app_settings.webhook_worker_poll_seconds,
    )
    retry_executor = WebhookRetryExecutor(
        retry_queue,
        webhook_repository,
        delivery_service,
        batch_size=app_settings.webhook_retry_batch_size,
        poll_interval=app_settings.webhook_retry_poll_seconds,
    )
    credential_cache = CredentialCache(app_settings)
    webhook_task = asyncio.create_task(
        webhook_worker.run(),
        name="telemetry-edge-webhooks",
    )
    retry_task = asyncio.create_task(
        retry_executor.run(),
        name="telemetry-edge-webhook-retries",
    )
    credential_task = asyncio.create_task(
        credential_cache.run(),
        name="telemetry-edge-credential-sync",
    )
    consumer = TelemetryConsumer(app_settings, handle)
    app.state.store = store
    app.state.fanout = fanout
    app.state.consumer = consumer
    app.state.credential_cache = credential_cache
    app.state.webhook_repository = webhook_repository
    app.state.webhook_admin_repository = webhook_admin_repository
    app.state.webhook_delivery_service = delivery_service
    app.state.webhook_worker = webhook_worker
    app.state.webhook_retry_executor = retry_executor
    consumer.start(asyncio.get_running_loop())
    logger.info(
        "telemetry-edge do tenant iniciado (app_id=%s, fila=%s)",
        app_settings.app_id,
        app_settings.edge_queue_name,
    )
    try:
        yield
    finally:
        consumer.stop()
        webhook_task.cancel()
        retry_task.cancel()
        credential_task.cancel()
        await asyncio.gather(
            webhook_task,
            retry_task,
            credential_task,
            return_exceptions=True,
        )
        await delivery_service.close()
        await webhook_repository.close()
        await webhook_admin_repository.close()
        await fanout.close()
        await store.close()


def create_app(
    app_settings: ConsumerSettings | None = None,
    *,
    with_lifespan: bool = True,
) -> FastAPI:
    """Monta a aplicação; testes usam ``with_lifespan=False``."""
    application = FastAPI(
        title="telemetry-edge",
        lifespan=lifespan if with_lifespan else None,
    )
    application.state.settings = app_settings or config_module.settings
    register_routes(application)
    return application


def register_routes(application: FastAPI) -> None:
    @application.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @application.get("/readyz")
    async def readyz() -> JSONResponse:
        store = getattr(application.state, "store", None)
        if store is None:
            return JSONResponse({"status": "unavailable"}, status_code=503)
        try:
            ping = getattr(store, "ping", None)
            if callable(ping):
                ready = await ping()
                if ready is False:
                    raise RuntimeError("SELECT 1 falhou")
            else:
                pool = store._require_pool()
                await pool.fetchval("SELECT 1")
        except Exception as exc:  # noqa: BLE001
            logger.warning("store indisponível no readyz: %s", exc)
            return JSONResponse({"status": "unavailable"}, status_code=503)
        return JSONResponse({"status": "ok"})

    for prefix in (INTERNAL_PREFIX, EXTERNAL_PREFIX):
        application.include_router(stream_router, prefix=prefix)
        application.include_router(history_router, prefix=prefix)
    application.include_router(
        external_telemetry_router, prefix=EXTERNAL_PREFIX
    )
    application.include_router(webhook_admin_router)


app = create_app()
