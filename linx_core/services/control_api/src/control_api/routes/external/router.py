"""Pacote das rotas externas ``/api/v1/ext/v1`` (#375).

Isolado do contrato interno do edge (``/internal/v1`` +
``X-Edge-Service-Token``): a única autenticação aceita aqui é
``Authorization: Bearer linx_live_...``.
"""

from __future__ import annotations

from fastapi import APIRouter
from fastapi.openapi.utils import get_openapi

from control_api.routes.external import (
    alerts,
    apps,
    devices,
    downlinks,
    network_connections,
)

EXTERNAL_PREFIX = "/api/v1/ext/v1"

router = APIRouter(prefix=EXTERNAL_PREFIX, tags=["External"])
router.include_router(apps.router)
router.include_router(devices.router)
router.include_router(alerts.router)
router.include_router(downlinks.router)
router.include_router(network_connections.router)

_EXTERNAL_ROUTES = [
    *apps.router.routes,
    *devices.router.routes,
    *alerts.router.routes,
    *downlinks.router.routes,
    *network_connections.router.routes,
]


@router.get("/openapi.json", include_in_schema=False)
def external_openapi() -> dict:
    """Spec pública apenas com as rotas externas (sem ``/internal``)."""
    schema = get_openapi(
        title="LINX External API",
        version="1.0.0",
        routes=_EXTERNAL_ROUTES,
    )
    schema["paths"] = {
        f"{EXTERNAL_PREFIX}{path}": item
        for path, item in schema.get("paths", {}).items()
    }
    return schema
