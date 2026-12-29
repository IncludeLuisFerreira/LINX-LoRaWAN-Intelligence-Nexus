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
from telemetry_edge.retention import RetentionPlanSync, RetentionWorker
from telemetry_edge.schema import ensure_webhook_schema
from telemetry_edge.store import TelemetryStore
from telemetry_edge.stream import router as stream_router
from telemetry_edge.usage import HttpUsageReporter
from telemetry_edge.webhook_admin import (
    SqlAlchemyWebhookAdminRepository,
)
from telemetry_edge.webhook_admin import router as webhook_admin_router
from telemetry_edge.webhook_delivery import WebhookDeliveryService
from telemetry_edge.webhook_dispatch import (
    SqlAlchemyWebhookRepository,
    WebhookDispatcher,
    WebhookReaper,
    WebhookWorker,
)
from telemetry_edge.webhook_queue import RedisWebhookQueue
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
        app_id=app_settings.app_id,
    )
    webhook_repository = SqlAlchemyWebhookRepository(
        app_settings.store_dsn, settings=app_settings
    )
    webhook_admin_repository = SqlAlchemyWebhookAdminRepository(
        app_settings.store_dsn, settings=app_settings
    )
    await store.connect()
    await ensure_webhook_schema(
        app_settings.store_dsn, schema=app_settings.store_schema
    )
    await fanout.connect()
    redis_client = getattr(fanout, "client", None)
    durable_queue = None
    if redis_client is not None:
        durable_queue = RedisWebhookQueue(
            redis_client,
            max_length=app_settings.webhook_queue_max_length,
            dlq_max_length=app_settings.webhook_dlq_max_length,
            max_age_seconds=app_settings.webhook_queue_max_age_seconds,
            lease_ttl_seconds=app_settings.webhook_lease_ttl_seconds,
            consumer_ttl_seconds=app_settings.webhook_consumer_ttl_seconds,
            max_attempts=8,
        )
        fanout.set_webhook_queue(durable_queue)
    await webhook_repository.connect()
    await webhook_admin_repository.connect()

    async def handle(app_id: str, item) -> None:
        # O telemetry_consumer é o único escritor da tabela `telemetry`.
        # O edge do tenant apenas difunde o evento ao vivo.
        await fanout.publish(app_id, item)

    usage_reporter = HttpUsageReporter(app_settings)
    delivery_service = WebhookDeliveryService(
        webhook_repository,
        timeout=app_settings.webhook_http_timeout_seconds,
        usage_reporter=usage_reporter,
    )
    retry_queue = None
    if redis_client is not None:
        retry_queue = RedisRetryQueue(
            redis_client,
            app_id=app_settings.app_id,
            max_attempts=8,
            dlq_max_length=app_settings.webhook_dlq_max_length,
        )
    dispatcher = WebhookDispatcher(
        webhook_repository,
        delivery_service,
        retry_queue=retry_queue,
    )
    webhook_worker = WebhookWorker(
        fanout,
        dispatcher,
        queue=durable_queue,
        app_id=app_settings.app_id,
        batch_size=app_settings.webhook_worker_batch_size,
        poll_interval=app_settings.webhook_worker_poll_seconds,
    )
    webhook_reaper = (
        WebhookReaper(
            durable_queue,
            app_settings.app_id,
            poll_interval=app_settings.webhook_reaper_poll_seconds,
        )
        if durable_queue is not None
        else None
    )
    retry_executor = WebhookRetryExecutor(
        retry_queue,  # type: ignore[arg-type]
        webhook_repository,
        delivery_service,
        batch_size=app_settings.webhook_retry_batch_size,
        poll_interval=app_settings.webhook_retry_poll_seconds,
        app_id=app_settings.app_id,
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
    reaper_task = (
        asyncio.create_task(
            webhook_reaper.run(),
            name="telemetry-edge-webhook-reaper",
        )
        if webhook_reaper is not None
        else None
    )
    credential_task = asyncio.create_task(
        credential_cache.run(),
        name="telemetry-edge-credential-sync",
    )
    plan_sync = RetentionPlanSync(app_settings)
    retention_worker = RetentionWorker(
        app_settings,
        app_settings.store_dsn,
        schema=app_settings.store_schema,
        plan_sync=plan_sync,
    )
    plan_sync_task = asyncio.create_task(
        plan_sync.run(),
        name="telemetry-edge-retention-plan-sync",
    )
    retention_task = asyncio.create_task(
        retention_worker.run(),
        name="telemetry-edge-retention-worker",
    )
    consumer = TelemetryConsumer(app_settings, handle)
    app.state.store = store
    app.state.fanout = fanout
    app.state.consumer = consumer
    app.state.credential_cache = credential_cache
    app.state.retention_plan_sync = plan_sync
    app.state.retention_worker = retention_worker
    app.state.webhook_repository = webhook_repository
    app.state.webhook_admin_repository = webhook_admin_repository
    app.state.webhook_delivery_service = delivery_service
    app.state.webhook_worker = webhook_worker
    app.state.webhook_retry_executor = retry_executor
    app.state.webhook_queue = durable_queue
    app.state.webhook_reaper = webhook_reaper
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
        if reaper_task is not None:
            reaper_task.cancel()
        credential_task.cancel()
        plan_sync_task.cancel()
        retention_task.cancel()
        await asyncio.gather(
            webhook_task,
            retry_task,
            *([reaper_task] if reaper_task is not None else []),
            credential_task,
            plan_sync_task,
            retention_task,
            return_exceptions=True,
        )
        await delivery_service.close()
        await usage_reporter.close()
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
