"""Auditoria das requisições externas autenticadas (#375)."""

from __future__ import annotations

import ipaddress
import logging
import time
import uuid
from collections.abc import Iterator
from datetime import datetime, timezone

from fastapi import Depends, HTTPException, Request, Response
from linx_shared.db.base import get_db
from linx_shared.models.api_credential import ApiCredential
from linx_shared.models.api_request_log import ApiRequestLog
from sqlalchemy.orm import Session

from control_api.auth import get_external_app_credential

logger = logging.getLogger(__name__)


def _client_ip(request: Request) -> str | None:
    if request.client is None:
        return None
    try:
        return str(ipaddress.ip_address(request.client.host))
    except ValueError:
        return None


def _request_id(request: Request) -> uuid.UUID | None:
    raw = request.headers.get("x-request-id")
    try:
        return uuid.UUID(str(raw))
    except (TypeError, ValueError):
        return None


def _status_code(request: Request, response: Response) -> int:
    if response.status_code is not None:
        return response.status_code
    route = request.scope.get("route")
    return int(getattr(route, "status_code", None) or 200)


def audit_external_request(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    credential: ApiCredential = Depends(get_external_app_credential),
) -> Iterator[None]:
    """Grava ``api_request_log`` sem body e sem ``Authorization``.

    Auditoria é best-effort: falhas de escrita nunca derrubam a requisição.
    """
    started = time.perf_counter()
    status_code: int | None = None
    try:
        yield
    except HTTPException as exc:
        status_code = exc.status_code
        raise
    finally:
        db.add(
            ApiRequestLog(
                credential_id=credential.id,
                application_id=credential.application_id,
                method=request.method,
                path=request.url.path,
                status_code=status_code or _status_code(request, response),
                latency_ms=int((time.perf_counter() - started) * 1000),
                client_ip=_client_ip(request),
                user_agent=request.headers.get("user-agent"),
                request_id=_request_id(request),
                created_at=datetime.now(timezone.utc),
            )
        )
        try:
            db.commit()
        except Exception as exc:  # noqa: BLE001 - não derruba a rota
            db.rollback()
            logger.warning(
                "failed to persist external api audit log: %s", exc
            )
