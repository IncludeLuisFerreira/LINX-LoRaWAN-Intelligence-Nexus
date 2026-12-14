"""Entrypoint HTTP do telemetry_edge do tenant.

O serviço lê o TimescaleDB local da aplicação (o ``telemetry_consumer`` é o
único escritor da tabela ``telemetry``). Nesta base ele expõe histórico em
``/internal/v1`` e ``/api/v1/ext/v1``, além de ``/healthz`` e ``/readyz``.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from telemetry_edge import config as config_module
from telemetry_edge.config import ConsumerSettings
from telemetry_edge.history import router as history_router
from telemetry_edge.store import TelemetryStore

logger = logging.getLogger(__name__)

# Prefixo interno usado pelo integration-edge (proxy) e alias público direto.
INTERNAL_PREFIX = "/internal/v1"
EXTERNAL_PREFIX = "/api/v1/ext/v1"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    app_settings: ConsumerSettings = app.state.settings
    store = TelemetryStore(
        app_settings.store_dsn,
        schema=app_settings.store_schema,
        min_size=app_settings.store_min_size,
        max_size=app_settings.store_max_size,
    )
    await store.connect()
    app.state.store = store
    logger.info(
        "telemetry-edge do tenant iniciado (app_id=%s)",
        app_settings.app_id,
    )
    try:
        yield
    finally:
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
        application.include_router(history_router, prefix=prefix)


app = create_app()
