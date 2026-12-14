"""Entrypoint HTTP do telemetry-edge (#367).

O processo consome o stream agregado, grava no store central e faz fan-out
por app. Os endpoints SSE (slice I) são consumidores diretos do ``Fanout``;
a entrega de webhooks roda em um worker dedicado (slice H) que drena as
listas Redis e persiste o estado no Postgres principal.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from telemetry_edge.board_delivery import BoardDeliveryService
from telemetry_edge.board_dispatch import (
    BoardDispatcher,
    BoardRetryExecutor,
    BoardWorker,
    IntegrationCache,
)
from telemetry_edge.board_repository import SqlAlchemyBoardRepository
from telemetry_edge.board_retry import RedisBoardRetryQueue
from telemetry_edge.boards.registry import all_adapters
from telemetry_edge.config import settings
from telemetry_edge.consumer import TelemetryConsumer
from telemetry_edge.fanout import Fanout
from telemetry_edge.history import router as history_router
from telemetry_edge.store import TelemetryStore
from telemetry_edge.stream import router as stream_router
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

# Prefixo interno usado pelo integration-edge (proxy) e alias público direto
# (mesmo contrato externo, útil para operação/testes).
INTERNAL_PREFIX = "/internal/v1"
EXTERNAL_PREFIX = "/api/v1/ext/v1"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    store = TelemetryStore(
        settings.store_url,
        schema=settings.store_schema,
        min_size=settings.store_min_size,
        max_size=settings.store_max_size,
    )
    fanout = Fanout(settings.ext_redis_url)
    webhook_repository = SqlAlchemyWebhookRepository(settings.webhook_db_url)
    await store.connect()
    await store.init_schema()
    await fanout.connect()
    await webhook_repository.connect()

    async def handle(app_id: str, item) -> None:
        inserted = await store.write(app_id, item)
        if inserted:
            await fanout.publish(app_id, item)

    delivery_service = WebhookDeliveryService(
        webhook_repository,
        timeout=settings.webhook_http_timeout_seconds,
    )

    board_repository = SqlAlchemyBoardRepository(
        settings.webhook_db_url,
        encryption_key=settings.linx_encryption_key,
    )
    await board_repository.connect()
    board_delivery_service = BoardDeliveryService(board_repository)
    board_retry_queue = RedisBoardRetryQueue(fanout.client)
    board_cache = IntegrationCache(
        board_repository,
        ttl_seconds=settings.board_cache_ttl_seconds,
    )
    board_adapters = all_adapters(timeout=settings.board_http_timeout_seconds)
    board_dispatcher = BoardDispatcher(
        board_cache,
        board_adapters,
        board_delivery_service,
        board_retry_queue,
    )
    board_worker = BoardWorker(
        fanout,
        board_dispatcher,
        batch_size=settings.board_worker_batch_size,
        poll_interval=settings.board_worker_poll_seconds,
    )
    board_retry_executor = BoardRetryExecutor(
        board_retry_queue,
        board_dispatcher,
        batch_size=settings.board_retry_batch_size,
        poll_interval=settings.board_retry_poll_seconds,
    )

    retry_queue = RedisRetryQueue(fanout.client)
    dispatcher = WebhookDispatcher(
        webhook_repository,
        delivery_service,
        retry_queue=retry_queue,
    )
    webhook_worker = WebhookWorker(
        fanout,
        dispatcher,
        batch_size=settings.webhook_worker_batch_size,
        poll_interval=settings.webhook_worker_poll_seconds,
    )
    retry_executor = WebhookRetryExecutor(
        retry_queue,
        webhook_repository,
        delivery_service,
        batch_size=settings.webhook_retry_batch_size,
        poll_interval=settings.webhook_retry_poll_seconds,
    )
    webhook_task = asyncio.create_task(
        webhook_worker.run(),
        name="telemetry-edge-webhooks",
    )
    retry_task = asyncio.create_task(
        retry_executor.run(),
        name="telemetry-edge-webhook-retries",
    )
    board_task = asyncio.create_task(
        board_worker.run(),
        name="telemetry-edge-boards",
    )
    board_retry_task = asyncio.create_task(
        board_retry_executor.run(),
        name="telemetry-edge-board-retries",
    )

    consumer = TelemetryConsumer(settings, handle)

    app.state.store = store
    app.state.fanout = fanout
    app.state.consumer = consumer
    app.state.webhook_worker = webhook_worker
    app.state.webhook_retry_executor = retry_executor
    app.state.board_worker = board_worker
    app.state.board_retry_executor = board_retry_executor
    consumer.start(asyncio.get_running_loop())
    logger.info(
        "telemetry-edge iniciado (fila %s)", settings.central_queue_name
    )
    try:
        yield
    finally:
        consumer.stop()
        webhook_task.cancel()
        retry_task.cancel()
        board_task.cancel()
        board_retry_task.cancel()
        await asyncio.gather(
            webhook_task,
            retry_task,
            board_task,
            board_retry_task,
            return_exceptions=True,
        )
        await delivery_service.close()
        await webhook_repository.close()
        await board_repository.close()
        for adapter in board_adapters.values():
            await adapter.close()
        await fanout.close()
        await store.close()


def create_app(*, with_lifespan: bool = True) -> FastAPI:
    """Monta a aplicação; testes usam ``with_lifespan=False``."""
    application = FastAPI(
        title="telemetry-edge",
        lifespan=lifespan if with_lifespan else None,
    )
    register_routes(application)
    return application


def register_routes(application: FastAPI) -> None:
    @application.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @application.get("/readyz")
    async def readyz() -> JSONResponse:
        store: TelemetryStore = application.state.store
        try:
            pool = store._require_pool()
            await pool.fetchval("SELECT 1")
        except Exception as exc:  # noqa: BLE001
            logger.warning("store indisponível no readyz: %s", exc)
            return JSONResponse({"status": "unavailable"}, status_code=503)
        return JSONResponse({"status": "ok"})

    for prefix in (INTERNAL_PREFIX, EXTERNAL_PREFIX):
        application.include_router(stream_router, prefix=prefix)
        application.include_router(history_router, prefix=prefix)


app = create_app()
