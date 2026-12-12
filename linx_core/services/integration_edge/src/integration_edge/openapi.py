"""OpenAPI dedicado da API externa (#367).

O documento público lista apenas as rotas ``/api/v1/ext/v1/*``; nada de
``/internal/*``, ``/tenant/*`` ou endpoints de saúde do próprio edge.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from fastapi.openapi.utils import get_openapi

API_PREFIX = "/api/v1/ext/v1"
OPENAPI_PATH = f"{API_PREFIX}/openapi.json"
PUBLIC_PATHS = (f"{API_PREFIX}/openapi.json",)

TAGS_METADATA = [
    {
        "name": "Apps",
        "description": "Aplicações acessíveis pela credencial.",
    },
    {
        "name": "Devices",
        "description": "Dispositivos LoRaWAN da aplicação.",
    },
    {
        "name": "Alerts",
        "description": "Alertas disparados pelas regras da aplicação.",
    },
    {
        "name": "Downlinks",
        "description": "Enfileiramento de mensagens para dispositivos.",
    },
    {
        "name": "Telemetry",
        "description": "Consulta histórica e stream SSE (telemetry-edge).",
    },
    {
        "name": "Webhooks",
        "description": "Configuração de webhooks e log de entregas.",
    },
]


def build_external_openapi(application: FastAPI) -> dict[str, Any]:
    spec = get_openapi(
        title=application.title,
        version=application.version,
        description=(
            "API externa headless do Linx. Autentique com "
            "`Authorization: Bearer linx_live_...`."
        ),
        routes=application.routes,
        tags=TAGS_METADATA,
    )
    paths = {
        path: operations
        for path, operations in spec.get("paths", {}).items()
        if path.startswith(API_PREFIX) and path not in PUBLIC_PATHS
    }
    spec["paths"] = paths
    spec["tags"] = TAGS_METADATA
    return spec
