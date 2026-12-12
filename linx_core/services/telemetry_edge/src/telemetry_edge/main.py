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

from telemetry_edge.config import settings
from telemetry_edge.consumer import TelemetryConsumer
from telemetry_edge.fanout import Fanout
from telemetry_edge.store import TelemetryStore
from telemetry_edge.webhook_delivery import WebhookDeliveryService
from telemetry_edge.webhook_dispatch import (
    SqlAlchemyWebhookRepository,
    WebhookDispatcher,
    WebhookWorker,
)

logger = logging.getLogger(__name__)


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
    dispatcher = WebhookDispatcher(webhook_repository, delivery_service)
    webhook_worker = WebhookWorker(
        fanout,
        dispatcher,
        batch_size=settings.webhook_worker_batch_size,
        poll_interval=settings.webhook_worker_poll_seconds,
    )
    webhook_task = asyncio.create_task(
        webhook_worker.run(),
        name="telemetry-edge-webhooks",
    )

    consumer = TelemetryConsumer(settings, handle)

    app.state.store = store
    app.state.fanout = fanout
    app.state.consumer = consumer
    app.state.webhook_worker = webhook_worker
    consumer.start(asyncio.get_running_loop())
    logger.info(
        "telemetry-edge iniciado (fila %s)", settings.central_queue_name
    )
    try:
        yield
    finally:
        consumer.stop()
        webhook_task.cancel()
        await asyncio.gather(webhook_task, return_exceptions=True)
        await delivery_service.close()
        await webhook_repository.close()
        await fanout.close()
        await store.close()


app = FastAPI(title="telemetry-edge", lifespan=lifespan)


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz")
async def readyz() -> JSONResponse:
    store: TelemetryStore = app.state.store
    try:
        pool = store._require_pool()
        await pool.fetchval("SELECT 1")
    except Exception as exc:  # noqa: BLE001
        logger.warning("store indisponível no readyz: %s", exc)
        return JSONResponse({"status": "unavailable"}, status_code=503)
    return JSONResponse({"status": "ok"})
