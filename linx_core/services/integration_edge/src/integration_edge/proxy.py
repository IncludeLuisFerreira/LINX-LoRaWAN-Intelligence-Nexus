"""Proxy request/response do edge para os backends internos (#367).

O edge remove qualquer header de identidade vindo do cliente e injeta os
headers internos confiáveis (``X-Edge-Service-Token`` e ``X-Linx-*``). A
resposta é sempre repassada em streaming, o que também preserva SSE sem
bufferização.
"""

from __future__ import annotations

import ipaddress
import logging
import uuid
from typing import Any

import httpx
from fastapi import HTTPException, Request, status
from linx_shared.security.secrets import derive_app_service_token
from starlette.background import BackgroundTask
from starlette.responses import StreamingResponse

from integration_edge.config import settings

logger = logging.getLogger(__name__)

EXT_PREFIX = "/api/v1/ext/v1"
BACKEND_CONTROL = "control_api"
BACKEND_TELEMETRY = "telemetry_edge"
TENANT_EDGE_URL_PATH = "/internal/v1/applications/{app_id}/telemetry-edge-url"

EDGE_SERVICE_TOKEN_HEADER = "X-Edge-Service-Token"
CREDENTIAL_ID_HEADER = "X-Linx-Credential-Id"
APP_ID_HEADER = "X-Linx-App-Id"
REQUEST_ID_HEADER = "X-Linx-Request-Id"
CLIENT_IP_HEADER = "X-Linx-Client-IP"

# Headers que nunca devem ser repassados (hop-by-hop/identidade).
_DROP_REQUEST_HEADERS = frozenset(
    {
        "host",
        "content-length",
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
        "authorization",
        "cookie",
        "x-edge-service-token",
        "x-linx-credential-id",
        "x-linx-app-id",
        "x-linx-request-id",
        "x-linx-client-ip",
    }
)
_DROP_RESPONSE_HEADERS = frozenset(
    {
        "content-length",
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
    }
)


def _app_service_token(app_id: Any) -> str:
    return derive_app_service_token(
        str(app_id), (settings.app_service_token_pepper or "").strip()
    )


def backend_base_url(backend: str, *, telemetry_edge_url: str = "") -> str:
    if backend == BACKEND_CONTROL:
        return settings.control_api_url.rstrip("/")
    if backend == BACKEND_TELEMETRY:
        if not telemetry_edge_url.strip():
            raise ValueError("tenant telemetry_edge_url is required")
        return telemetry_edge_url.strip().rstrip("/")
    raise ValueError(f"unknown backend: {backend}")


async def resolve_telemetry_edge_url(
    request: Request,
    credential: dict[str, Any] | None,
    *,
    client: httpx.AsyncClient,
) -> str:
    """Resolve a URL do telemetry_edge do tenant da aplicação da requisição.

    O fallback de configuração existe apenas para testes/ferramentas locais e
    fica vazio em produção, onde a resolução é sempre por aplicação no
    ``control_api``.
    """
    fallback = settings.telemetry_edge_url_fallback.strip().rstrip("/")
    if fallback:
        return fallback

    app_id = (
        credential.get("application_id") if credential is not None else None
    )
    if not app_id:
        app_id = request.path_params.get("app_id")
    if not app_id:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Upstream service unavailable",
        )

    url = (
        f"{settings.control_api_url.rstrip('/')}"
        + TENANT_EDGE_URL_PATH.format(app_id=app_id)
    )
    try:
        response = await client.get(
            url,
            headers={
                EDGE_SERVICE_TOKEN_HEADER: _app_service_token(app_id),
                APP_ID_HEADER: str(app_id),
            },
            timeout=settings.upstream_timeout_seconds,
        )
    except httpx.HTTPError as exc:
        logger.warning(
            "tenant telemetry edge resolution unavailable: %s",
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Upstream service unavailable",
        ) from exc

    if response.status_code != 200:
        logger.warning(
            "tenant telemetry edge resolution failed: status=%s",
            response.status_code,
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Telemetry edge unavailable",
        )
    try:
        payload = response.json()
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Telemetry edge unavailable",
        ) from exc
    tenant_url = (
        payload.get("telemetry_edge_url")
        if isinstance(payload, dict)
        else None
    )
    if not isinstance(tenant_url, str) or not tenant_url.strip():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Telemetry edge unavailable",
        )
    return tenant_url.strip().rstrip("/")


def build_upstream_url(
    request: Request, backend: str, *, telemetry_edge_url: str = ""
) -> str:
    path = request.url.path
    suffix = path[len(EXT_PREFIX) :] if path.startswith(EXT_PREFIX) else path
    base_url = backend_base_url(backend, telemetry_edge_url=telemetry_edge_url)
    url = f"{base_url}/internal/v1{suffix}"
    query = request.url.query
    if query:
        url = f"{url}?{query}"
    return url


def client_ip(request: Request) -> str | None:
    # O edge só é alcançável pelo api-gateway; honra o primeiro IP da cadeia
    # encaminhada, validando o formato para nunca injetar lixo no backend.
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        candidate = forwarded.split(",", 1)[0].strip()
        try:
            return str(ipaddress.ip_address(candidate))
        except ValueError:
            pass
    if request.client is None:
        return None
    return request.client.host


def build_request_headers(
    request: Request,
    credential: dict[str, Any] | None,
    request_id: str,
) -> dict[str, str]:
    """Headers internos confiáveis do edge.

    ``credential`` é ``None`` no fluxo de browser do SSE, onde a autenticação
    é feita no ``telemetry_edge`` pelo ticket efêmero. Nesse caso o edge
    **não** injeta ``X-Edge-Service-Token``/``X-Linx-App-Id``: esses headers
    seriam uma identidade confiável sem que o edge tenha validado nada.
    """
    headers = {
        name: value
        for name, value in request.headers.items()
        if name.lower() not in _DROP_REQUEST_HEADERS
    }
    headers[REQUEST_ID_HEADER] = request_id
    ip = client_ip(request)
    if ip is not None:
        headers[CLIENT_IP_HEADER] = ip
    if credential is None:
        return headers
    app_id = str(credential["application_id"])
    headers[EDGE_SERVICE_TOKEN_HEADER] = _app_service_token(app_id)
    headers[CREDENTIAL_ID_HEADER] = str(credential["credential_id"])
    headers[APP_ID_HEADER] = app_id
    return headers


def _response_headers(upstream: httpx.Response) -> dict[str, str]:
    return {
        name: value
        for name, value in upstream.headers.items()
        if name.lower() not in _DROP_RESPONSE_HEADERS
    }


async def proxy(
    request: Request,
    credential: dict[str, Any] | None,
    backend: str,
    *,
    streaming: bool = False,
    request_id: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> StreamingResponse:
    """Encaminha a requisição ao backend e devolve a resposta em stream."""
    if client is None:
        from integration_edge.clients import get_http_client

        client = get_http_client()

    request_id = request_id or getattr(request.state, "request_id", None)
    if not request_id:
        request_id = str(uuid.uuid4())

    headers = build_request_headers(request, credential, request_id)
    body = await request.body()
    telemetry_edge_url = ""
    if backend == BACKEND_TELEMETRY:
        telemetry_edge_url = await resolve_telemetry_edge_url(
            request, credential, client=client
        )
    url = build_upstream_url(
        request, backend, telemetry_edge_url=telemetry_edge_url
    )
    timeout = (
        httpx.Timeout(settings.upstream_timeout_seconds, read=None)
        if streaming
        else httpx.Timeout(settings.upstream_timeout_seconds)
    )

    upstream_request = client.build_request(
        request.method,
        url,
        headers=headers,
        content=body,
        timeout=timeout,
    )
    try:
        upstream = await client.send(upstream_request, stream=True)
    except httpx.HTTPError as exc:
        logger.warning(
            "upstream %s unavailable: %s", backend, type(exc).__name__
        )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Upstream service unavailable",
        ) from exc

    response_headers = _response_headers(upstream)
    if streaming:
        # Defesa em profundidade: mesmo que o gateway esteja mal configurado,
        # o SSE não deve ser retido por buffering de proxies intermediários.
        response_headers.setdefault("Cache-Control", "no-cache")
        response_headers.setdefault("X-Accel-Buffering", "no")

    return StreamingResponse(
        upstream.aiter_raw(),
        status_code=upstream.status_code,
        headers=response_headers,
        background=BackgroundTask(upstream.aclose),
    )
