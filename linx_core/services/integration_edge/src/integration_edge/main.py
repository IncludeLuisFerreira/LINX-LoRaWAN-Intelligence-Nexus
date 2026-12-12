"""Serviço ``integration-edge`` (#367): borda pública da API externa."""

from __future__ import annotations

import logging

from fastapi import FastAPI, Response, status

from integration_edge.config import settings
from integration_edge.redis_client import get_redis

logger = logging.getLogger(__name__)

API_PREFIX = "/api/v1/ext/v1"
OPENAPI_PATH = f"{API_PREFIX}/openapi.json"


def redis_ready() -> bool:
    try:
        return bool(get_redis().ping())
    except Exception:  # pragma: no cover - depende do ambiente
        return False


def create_app() -> FastAPI:
    application = FastAPI(
        title="Linx External API",
        version="1.0.0",
        # O único documento OpenAPI público é o dedicado, só com rotas
        # externas; não exponha /docs, /redoc ou /openapi.json padrão.
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @application.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @application.get("/ready")
    def ready(response: Response) -> dict[str, object]:
        if not redis_ready():
            response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
            return {"status": "unavailable", "redis": False}
        return {"status": "ok", "redis": True}

    return application


app = create_app()
