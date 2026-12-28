"""Serviço ``integration-edge`` (#367): borda pública da API externa."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
import uuid
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import (
    APIRouter,
    Depends,
    FastAPI,
    HTTPException,
    Request,
    Response,
    status,
)

from integration_edge.audit import audit_queue, build_entry
from integration_edge.auth import authenticate
from integration_edge.cache import CredentialCache
from integration_edge.clients import close_http_client, get_http_client
from integration_edge.config import settings
from integration_edge.openapi import build_external_openapi
from integration_edge.proxy import (
    BACKEND_CONTROL,
    BACKEND_TELEMETRY,
    EXT_PREFIX,
    proxy,
)
from integration_edge.rate_limit import rate_limit
from integration_edge.redis_client import get_redis

logger = logging.getLogger(__name__)

API_PREFIX = EXT_PREFIX
OPENAPI_PATH = f"{API_PREFIX}/openapi.json"
NOT_FOUND_DETAIL = "Application not found!"


def redis_ready() -> bool:
    try:
        return bool(get_redis().ping())
    except Exception:  # pragma: no cover - depende do ambiente
        return False


def get_request_client(request: Request) -> httpx.AsyncClient:
    injected = getattr(request.app.state, "http_client", None)
    if injected is not None:
        return injected
    return get_http_client()


def get_request_cache(request: Request) -> CredentialCache:
    injected = getattr(request.app.state, "credential_cache", None)
    if injected is not None:
        return injected
    return CredentialCache()


async def authenticate_request(request: Request) -> None:
    credential = await authenticate(
        request.headers.get("authorization"),
        cache=get_request_cache(request),
        client=get_request_client(request),
    )
    request.state.credential = credential


def _same_app(left: Any, right: Any) -> bool:
    """Compara UUIDs de app normalizando formato/caixa."""
    try:
        return uuid.UUID(str(left)) == uuid.UUID(str(right))
    except (AttributeError, TypeError, ValueError):
        return False


def _credential(request: Request) -> dict[str, Any]:
    credential = getattr(request.state, "credential", None)
    if credential is None:  # defensivo: a dependency já autenticou
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid API key",
        )
    return credential


async def dispatch(
    request: Request,
    *,
    scope: str,
    backend: str,
    streaming: bool = False,
) -> Response:
    """Pipeline pós-auth: isolamento de app, rate limit, escopo e proxy."""
    credential = _credential(request)

    app_id = request.path_params.get("app_id")
    if app_id is not None and not _same_app(
        credential.get("application_id"), app_id
    ):
        # Nunca repassa nem revela a existência de outra aplicação.
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND_DETAIL
        )

    limit_result = rate_limit(str(credential["credential_id"]))

    if scope not in (credential.get("scopes") or []):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Insufficient scope",
        )

    request.state.request_id = str(uuid.uuid4())
    response = await proxy(
        request,
        credential,
        backend,
        streaming=streaming,
        request_id=request.state.request_id,
        client=get_request_client(request),
    )
    response.headers.update(limit_result.headers())
    return response


def _make_endpoint(scope: str, backend: str, streaming: bool = False):
    async def endpoint(request: Request) -> Response:
        return await dispatch(
            request, scope=scope, backend=backend, streaming=streaming
        )

    return endpoint


async def stream_endpoint(request: Request) -> Response:
    """SSE por app: ticket efêmero (browser) ou API key (server-to-server).

    O browser não envia ``Authorization``: apresenta só ``?ticket=``, que o
    ``telemetry_edge`` valida (assinatura, expiração e escopo da app). Nesse
    caminho o edge **não** autentica nem injeta identidade interna — apenas
    repassa o stream. Com ``Authorization: Bearer`` o fluxo normal do edge
    (auth, isolamento de app, escopo, rate limit e headers internos) é
    preservado. A API key nunca é aceita na query string.
    """
    if request.query_params.get("ticket"):
        request.state.request_id = str(uuid.uuid4())
        return await proxy(
            request,
            None,
            BACKEND_TELEMETRY,
            streaming=True,
            request_id=request.state.request_id,
            client=get_request_client(request),
        )
    # Caminho server-to-server: mantém auth, isolamento, escopo e rate limit.
    await authenticate_request(request)
    return await dispatch(
        request,
        scope="telemetry:read",
        backend=BACKEND_TELEMETRY,
        streaming=True,
    )


STREAM_OPENAPI_EXTRA = {
    "description": (
        "Stream SSE da aplicação. Autentique com "
        "`Authorization: Bearer linx_live_...` (server-to-server) ou obtenha "
        "um ticket efêmero em `POST /apps/{app_id}/stream/tickets` e use "
        "`?ticket=...` (browser). A API key nunca é aceita na query string."
    ),
    "parameters": [
        {
            "name": "ticket",
            "in": "query",
            "required": False,
            "schema": {"type": "string"},
            "description": (
                "Ticket efêmero emitido por "
                "`POST /apps/{app_id}/stream/tickets`. "
                "Alternativa ao header Authorization no browser."
            ),
        }
    ],
}


def register_stream_routes(router: APIRouter) -> None:
    """Rota SSE: autenticação condicional (ticket ou API key)."""
    router.add_api_route(
        "/apps/{app_id}/stream",
        stream_endpoint,
        methods=["GET"],
        name="external_get_/apps/{app_id}/stream",
        tags=["Telemetry"],
        openapi_extra=STREAM_OPENAPI_EXTRA,
    )


def register_external_routes(router: APIRouter) -> None:
    """Rotas REST externas: proxy puro para os backends internos."""
    routes = [
        ("GET", "/apps/{app_id}", "apps:read", BACKEND_CONTROL, False),
        (
            "GET",
            "/apps/{app_id}/devices",
            "devices:read",
            BACKEND_CONTROL,
            False,
        ),
        (
            "POST",
            "/apps/{app_id}/devices",
            "devices:write",
            BACKEND_CONTROL,
            False,
        ),
        (
            "DELETE",
            "/apps/{app_id}/devices/{dev_eui}",
            "devices:write",
            BACKEND_CONTROL,
            False,
        ),
        (
            "GET",
            "/apps/{app_id}/alerts",
            "alerts:read",
            BACKEND_CONTROL,
            False,
        ),
        (
            "POST",
            "/apps/{app_id}/devices/{dev_eui}/downlinks",
            "downlinks:write",
            BACKEND_CONTROL,
            False,
        ),
        (
            "GET",
            "/apps/{app_id}/devices/{dev_eui}/telemetry",
            "telemetry:read",
            BACKEND_TELEMETRY,
            False,
        ),
        (
            "GET",
            "/apps/{app_id}/telemetry",
            "telemetry:read",
            BACKEND_TELEMETRY,
            False,
        ),
        (
            "GET",
            "/apps/{app_id}/webhooks",
            "webhooks:read",
            BACKEND_CONTROL,
            False,
        ),
        (
            "POST",
            "/apps/{app_id}/webhooks",
            "webhooks:write",
            BACKEND_CONTROL,
            False,
        ),
        (
            "PATCH",
            "/apps/{app_id}/webhooks/{webhook_id}",
            "webhooks:write",
            BACKEND_CONTROL,
            False,
        ),
        (
            "DELETE",
            "/apps/{app_id}/webhooks/{webhook_id}",
            "webhooks:write",
            BACKEND_CONTROL,
            False,
        ),
        (
            "GET",
            "/apps/{app_id}/webhooks/{webhook_id}/deliveries",
            "webhooks:read",
            BACKEND_CONTROL,
            False,
        ),
        (
            "POST",
            "/apps/{app_id}/webhooks/{webhook_id}/rotate-secret",
            "webhooks:write",
            BACKEND_CONTROL,
            False,
        ),
        (
            "POST",
            "/apps/{app_id}/webhooks/{webhook_id}/deliveries/"
            "{delivery_id}/replay",
            "webhooks:write",
            BACKEND_CONTROL,
            False,
        ),
        (
            "GET",
            "/apps/{app_id}/webhooks/{webhook_id}/dlq",
            "webhooks:read",
            BACKEND_CONTROL,
            False,
        ),
        (
            "POST",
            "/apps/{app_id}/stream/tickets",
            "telemetry:read",
            BACKEND_TELEMETRY,
            False,
        ),
    ]
    for method, path, scope, backend, streaming in routes:
        router.add_api_route(
            path,
            _make_endpoint(scope, backend, streaming),
            methods=[method],
            name=f"external_{method.lower()}_{path}",
            tags=[_tag_for(path)],
        )


def _tag_for(path: str) -> str:
    if "/webhooks" in path:
        return "Webhooks"
    if "/stream" in path or "/telemetry" in path:
        return "Telemetry"
    if "/downlinks" in path:
        return "Downlinks"
    if "/alerts" in path:
        return "Alerts"
    if "/devices" in path:
        return "Devices"
    return "Apps"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    task = None
    if settings.audit_worker_enabled:
        task = asyncio.create_task(audit_queue.run_forever())
    try:
        yield
    finally:
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        with contextlib.suppress(Exception):
            await audit_queue.flush()
        await close_http_client()


def create_app() -> FastAPI:
    application = FastAPI(
        title="Linx External API",
        version="1.0.0",
        # O único documento OpenAPI público é o dedicado, só com rotas
        # externas; não exponha /docs, /redoc ou /openapi.json padrão.
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )

    @application.middleware("http")
    async def audit_middleware(request: Request, call_next):
        start = time.perf_counter()
        response = await call_next(request)
        path = request.url.path
        if path.startswith(API_PREFIX) and path != OPENAPI_PATH:
            latency_ms = int((time.perf_counter() - start) * 1000)
            audit_queue.enqueue(
                build_entry(
                    request,
                    response.status_code,
                    latency_ms,
                    getattr(request.state, "credential", None),
                )
            )
        return response

    @application.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @application.get("/ready")
    def ready(response: Response) -> dict[str, object]:
        if not redis_ready():
            response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
            return {"status": "unavailable", "redis": False}
        return {"status": "ok", "redis": True}

    @application.get(OPENAPI_PATH, name="external_openapi")
    def external_openapi() -> dict[str, Any]:
        # Público (sem API key), mas só expõe rotas externas.
        return build_external_openapi(application)

    external_router = APIRouter(
        prefix=API_PREFIX,
        dependencies=[Depends(authenticate_request)],
    )
    register_external_routes(external_router)
    application.include_router(external_router)

    # SSE fora do router autenticado: a auth é condicional (ticket ou chave).
    stream_router = APIRouter(prefix=API_PREFIX)
    register_stream_routes(stream_router)
    application.include_router(stream_router)
    return application


app = create_app()


__all__ = [
    "app",
    "audit_queue",
    "create_app",
    "dispatch",
    "redis_ready",
    "register_external_routes",
    "register_stream_routes",
    "stream_endpoint",
]
