"""Endpoint externo autenticado de leitura de telemetria do tenant.

A credencial dedicada (``Authorization: Bearer <token>``) é validada
localmente pelo cache sincronizado do ``control_api``. Toda consulta é
escopada pelo ``APP_ID`` do processo; o endpoint não aceita ``app_id``.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request, status

from telemetry_edge import config as config_module
from telemetry_edge.config import ConsumerSettings
from telemetry_edge.history import _cursor, _serialize
from telemetry_edge.models import parse_timestamp

logger = logging.getLogger(__name__)

router = APIRouter(tags=["External Telemetry"])

DEFAULT_LIMIT = 100
MAX_LIMIT = 1000


def _settings_for_request(request: Request) -> ConsumerSettings:
    configured = getattr(request.app.state, "settings", None)
    if isinstance(configured, ConsumerSettings):
        return configured
    return config_module.settings


def _bearer_token(request: Request) -> str | None:
    header = request.headers.get("authorization")
    if not header:
        return None
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return None
    return token.strip()


def _authorize(request: Request, token: str) -> None:
    cache = getattr(request.app.state, "credential_cache", None)
    if cache is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credential",
        )
    code, detail = cache.is_authorized(token)
    if code == status.HTTP_200_OK:
        return
    raise HTTPException(
        status_code=code,
        detail=detail or "Invalid credential",
    )


def _validate_timestamp(value: str | None, name: str) -> str | None:
    if value is None:
        return None
    try:
        parse_timestamp(value)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Invalid {name}",
        ) from exc
    return value


def _validate_cursor(before: str | None) -> str | None:
    if before is None:
        return None
    parts = before.split("|")
    if len(parts) not in (1, 3):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Invalid cursor",
        )
    try:
        parse_timestamp(parts[0])
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Invalid cursor",
        ) from exc
    return before


@router.get("/telemetry")
async def external_telemetry(
    request: Request,
    dev_eui: str | None = Query(default=None),
    from_: str | None = Query(default=None, alias="from"),
    to: str | None = Query(default=None),
    limit: int = Query(default=DEFAULT_LIMIT),
    before: str | None = Query(default=None),
) -> dict[str, Any]:
    """Retorna telemetria paginada do app do tenant, mais recente primeiro."""
    token = _bearer_token(request)
    if token is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid credential",
        )
    _authorize(request, token)

    if limit < 1 or limit > MAX_LIMIT:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Invalid limit",
        )
    from_ = _validate_timestamp(from_, "from")
    to = _validate_timestamp(to, "to")
    _validate_cursor(before)

    app_id = _settings_for_request(request).app_id
    store = getattr(request.app.state, "store", None)
    if store is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Telemetry store unavailable",
        )
    try:
        rows = await store.query(
            app_id,
            dev_eui=dev_eui,
            from_=from_,
            to=to,
            limit=limit,
            before=before,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Invalid cursor",
        ) from exc
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "store local indisponível no endpoint externo: %s",
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Telemetry store unavailable",
        ) from exc

    return {
        "items": [_serialize(row) for row in rows],
        "next_cursor": _cursor(rows[-1]) if rows else None,
    }
