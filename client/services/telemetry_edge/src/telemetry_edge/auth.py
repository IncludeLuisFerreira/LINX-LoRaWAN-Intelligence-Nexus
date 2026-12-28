"""Autenticação das rotas do telemetry_edge do tenant.

Existem três caminhos confiáveis, todos restritos ao ``APP_ID`` do processo:

* **integration-edge**: o edge já validou a API key, o escopo e o isolamento
  de app; ele injeta ``X-Edge-Service-Token`` e ``X-Linx-App-Id``. Aqui o
  token é comparado em tempo constante e o app do header precisa bater com o
  app da rota e com o ``APP_ID`` do tenant.
* **acesso direto (testes/operador)**: ``Authorization: Bearer linx_live_...``
  é revalidado contra o ``control_api``.
* **quando o edge emite**: ``?ticket=`` é um JWT efêmero ``type=stream``
  com escopo de app.

A API key nunca é aceita na query string: o browser usa apenas o ticket.
"""

from __future__ import annotations

import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, NoReturn

import httpx
import jwt
from fastapi import HTTPException, Query, Request, status

from telemetry_edge import config as config_module
from telemetry_edge.config import ConsumerSettings

EDGE_SERVICE_TOKEN_HEADER = "X-Edge-Service-Token"
APP_ID_HEADER = "X-Linx-App-Id"
CREDENTIAL_ID_HEADER = "X-Linx-Credential-Id"
TELEMETRY_READ_SCOPE = "telemetry:read"
TICKET_TYPE = "stream"

CredentialValidator = Callable[[str], Awaitable[dict[str, Any] | None]]
VALIDATE_PATH = "/internal/v1/api-credentials/validate"


@dataclass(frozen=True)
class Principal:
    """Identidade resolvida para a requisição atual."""

    app_id: str
    credential_id: str | None = None
    via: str = "edge"


def _unauthorized(
    detail: str = "Could not validate credentials",
) -> NoReturn:
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED, detail=detail
    )


def _not_found() -> NoReturn:
    # App divergente nunca revela a existência de outra aplicação.
    raise HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail="Application not found!",
    )


def same_app(left: Any, right: Any) -> bool:
    """Compara apps normalizando UUIDs e tolerando ids textuais de teste."""
    if left is None or right is None:
        return False
    try:
        return uuid.UUID(str(left)) == uuid.UUID(str(right))
    except (AttributeError, TypeError, ValueError):
        return str(left) == str(right)


def _settings_for_request(request: Request) -> ConsumerSettings:
    configured = getattr(request.app.state, "settings", None)
    if isinstance(configured, ConsumerSettings):
        return configured
    return config_module.settings


def ticket_secret(
    app_settings: ConsumerSettings | None = None,
) -> str:
    """Segredo HMAC do ticket; cai para o token do edge (segredo comum)."""
    settings = app_settings or config_module.settings
    secret = (
        settings.stream_ticket_secret or settings.app_service_token or ""
    ).strip()
    if not secret:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Stream tickets are not configured",
        )
    return secret


def issue_stream_ticket(
    app_id: str,
    *,
    ttl_seconds: int | None = None,
    app_settings: ConsumerSettings | None = None,
) -> tuple[str, int]:
    """Emite um JWT curto com escopo da app para o browser."""
    settings = app_settings or config_module.settings
    ttl = int(ttl_seconds or settings.stream_ticket_ttl_seconds)
    ttl = max(1, ttl)
    now = datetime.now(timezone.utc)
    claims = {
        "type": TICKET_TYPE,
        "app_id": str(app_id),
        "jti": uuid.uuid4().hex,
        "iat": now,
        "exp": now + timedelta(seconds=ttl),
    }
    token = jwt.encode(claims, ticket_secret(settings), algorithm="HS256")
    return token, ttl


def verify_stream_ticket(
    ticket: str,
    app_id: str,
    *,
    app_settings: ConsumerSettings | None = None,
) -> Principal:
    """Valida assinatura/expiração e o escopo de app do ticket."""
    try:
        claims = jwt.decode(
            ticket,
            ticket_secret(app_settings),
            algorithms=["HS256"],
            options={"require": ["exp"]},
        )
    except jwt.InvalidTokenError:
        _unauthorized("Invalid stream ticket")
    if claims.get("type") != TICKET_TYPE:
        _unauthorized("Invalid stream ticket")
    if not same_app(claims.get("app_id"), app_id):
        _not_found()
    return Principal(app_id=str(app_id), via="ticket")


def _edge_token_configured(settings: ConsumerSettings) -> str:
    expected = (settings.app_service_token or "").strip()
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Application service token is not configured",
        )
    return expected


def _from_edge_headers(
    request: Request,
    app_id: str,
    settings: ConsumerSettings,
) -> Principal | None:
    token = request.headers.get(EDGE_SERVICE_TOKEN_HEADER)
    if token is None:
        return None
    header_app = request.headers.get(APP_ID_HEADER)
    if header_app is None:
        _unauthorized()
    if not same_app(header_app, app_id) or not same_app(
        settings.app_id, app_id
    ):
        _not_found()
    expected = _edge_token_configured(settings)
    if not secrets.compare_digest(
        token.encode("utf-8"), expected.encode("utf-8")
    ):
        return None
    return Principal(
        app_id=str(app_id),
        credential_id=request.headers.get(CREDENTIAL_ID_HEADER),
        via="edge",
    )


async def _default_validator(
    key: str,
    settings: ConsumerSettings,
) -> dict[str, Any] | None:
    """Revalida a API key no control_api (mesmo caminho usado pelo edge)."""
    url = f"{settings.control_api_url.rstrip('/')}{VALIDATE_PATH}"
    headers = {
        EDGE_SERVICE_TOKEN_HEADER: _edge_token_configured(settings),
        APP_ID_HEADER: settings.app_id,
    }
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            response = await client.post(
                url, json={"key": key}, headers=headers
            )
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Credential validation unavailable",
        ) from exc
    if response.status_code in (401, 403):
        return None
    if response.status_code != 200:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Credential validation unavailable",
        )
    try:
        return response.json()
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Credential validation unavailable",
        ) from exc


def _credential_validator(
    request: Request,
) -> CredentialValidator:
    injected = getattr(request.app.state, "credential_validator", None)
    if injected is not None:
        return injected
    settings = _settings_for_request(request)

    async def validate(key: str) -> dict[str, Any] | None:
        return await _default_validator(key, settings)

    return validate


def _bearer_token(request: Request) -> str | None:
    header = request.headers.get("authorization")
    if not header:
        return None
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        _unauthorized("Invalid API key")
    return token.strip()


async def _from_bearer(
    request: Request,
    app_id: str,
    settings: ConsumerSettings,
) -> Principal | None:
    key = _bearer_token(request)
    if key is None:
        return None
    credential = await _credential_validator(request)(key)
    if credential is None:
        _unauthorized("Invalid API key")
    if not same_app(credential.get("application_id"), app_id):
        _not_found()
    scopes = credential.get("scopes") or []
    if TELEMETRY_READ_SCOPE not in scopes:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Insufficient scope",
        )
    return Principal(
        app_id=str(app_id),
        credential_id=(
            str(credential["credential_id"])
            if credential.get("credential_id") is not None
            else None
        ),
        via="bearer",
    )


async def _authenticate(
    request: Request, app_id: str, *, ticket: str | None
) -> Principal:
    settings = _settings_for_request(request)
    # Isolamento por processo: o tenant só serve o próprio APP_ID.
    if not same_app(settings.app_id, app_id):
        _not_found()

    if ticket:
        return verify_stream_ticket(ticket, app_id, app_settings=settings)

    principal = _from_edge_headers(request, app_id, settings)
    if principal is not None:
        return principal

    principal = await _from_bearer(request, app_id, settings)
    if principal is not None:
        return principal

    _unauthorized()


async def require_stream_access(
    request: Request,
    app_id: str,
    ticket: str | None = Query(default=None),
) -> Principal:
    """Dependency do SSE: aceita edge, bearer ou ticket efêmero."""
    return await _authenticate(request, app_id, ticket=ticket)


async def require_read_access(request: Request, app_id: str) -> Principal:
    """Dependency do histórico e da emissão de ticket (sem ticket)."""
    return await _authenticate(request, app_id, ticket=None)
