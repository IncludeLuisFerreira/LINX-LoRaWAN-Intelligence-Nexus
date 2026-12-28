"""Autenticação da API externa no edge (#367).

Fluxo: extrai ``Authorization: Bearer linx_live_...``, valida o formato,
consulta o cache por ``key_prefix`` e, em caso de miss, delega ao endpoint
interno ``/internal/v1/api-credentials/validate`` do ``control_api``.

A chave completa nunca é logada nem persistida: só o prefixo identifica a
entrada de cache e a chave é enviada ao ``control_api`` apenas para o HMAC.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from typing import Any

import httpx
from fastapi import HTTPException, status
from linx_shared.api_keys import KEY_PREFIX, key_prefix_from_key
from linx_shared.security.internal_signature import sign_internal_request

from integration_edge.cache import CredentialCache
from integration_edge.config import settings

logger = logging.getLogger(__name__)

VALIDATE_PATH = "/internal/v1/api-credentials/validate"
INVALID_KEY_DETAIL = "Invalid API key"
UNAVAILABLE_DETAIL = "Credential validation unavailable"

# Segmento aleatório: 43 chars base64url sem padding.
_KEY_PATTERN = re.compile(r"^" + re.escape(KEY_PREFIX) + r"[A-Za-z0-9_-]{43}$")


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=INVALID_KEY_DETAIL,
    )


def extract_bearer_key(header: str | None) -> str:
    """Devolve a chave crua ou levanta ``401`` para header inválido."""
    if not header:
        raise _unauthorized()
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer":
        raise _unauthorized()
    key = token.strip()
    if not _KEY_PATTERN.fullmatch(key):
        raise _unauthorized()
    return key


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _is_expired(expires_at: Any) -> bool:
    if expires_at is None:
        return False
    if isinstance(expires_at, datetime):
        value = expires_at
    else:
        try:
            value = datetime.fromisoformat(str(expires_at))
        except ValueError:
            # Formato desconhecido: deixa o control_api decidir.
            return False
    return _as_utc(value) <= datetime.now(timezone.utc)


async def _validate_with_control_api(
    key: str, client: httpx.AsyncClient
) -> dict[str, Any]:
    url = f"{settings.control_api_url.rstrip('/')}{VALIDATE_PATH}"
    body = json.dumps({"key": key}, separators=(",", ":")).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        **sign_internal_request(
            settings.edge_service_token, "POST", VALIDATE_PATH, body
        ),
    }
    try:
        response = await client.post(
            url,
            content=body,
            headers=headers,
            timeout=settings.upstream_timeout_seconds,
        )
    except httpx.HTTPError as exc:
        logger.warning(
            "credential validation unavailable: %s", type(exc).__name__
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=UNAVAILABLE_DETAIL,
        ) from exc

    if response.status_code in (401, 403):
        raise _unauthorized()
    if response.status_code >= 500:
        logger.warning(
            "credential validation backend error: %s", response.status_code
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=UNAVAILABLE_DETAIL,
        )
    if response.status_code != 200:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=UNAVAILABLE_DETAIL,
        )

    try:
        payload = response.json()
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=UNAVAILABLE_DETAIL,
        ) from exc
    if not isinstance(payload, dict) or not {
        "credential_id",
        "application_id",
        "scopes",
    }.issubset(payload):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=UNAVAILABLE_DETAIL,
        )
    return payload


async def authenticate(
    header: str | None,
    *,
    cache: CredentialCache | None = None,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Valida o header e devolve ``credential_id``, app e escopos."""
    key = extract_bearer_key(header)
    prefix = key_prefix_from_key(key)
    cache = cache or CredentialCache()

    cached: dict[str, Any] | None = None
    try:
        cached = cache.get(prefix)
    except Exception as exc:  # Redis fora: cai para o control_api.
        logger.warning("credential cache unavailable: %s", type(exc).__name__)

    if cached is not None:
        if not _is_expired(cached.get("expires_at")):
            return cached
        try:
            cache.invalidate(prefix)
        except Exception:
            pass

    if client is None:
        # Import tardio evita ciclo main -> auth -> clients.
        from integration_edge.clients import get_http_client

        client = get_http_client()

    credential = await _validate_with_control_api(key, client)

    try:
        cache.set(prefix, credential)
    except Exception as exc:
        logger.warning("credential cache write failed: %s", type(exc).__name__)
    return credential


def invalidate(prefix: str, *, cache: CredentialCache | None = None) -> None:
    """Remove a credencial do cache (revogação/rotação)."""
    try:
        (cache or CredentialCache()).invalidate(prefix)
    except Exception as exc:
        logger.warning(
            "credential cache invalidation failed: %s", type(exc).__name__
        )
