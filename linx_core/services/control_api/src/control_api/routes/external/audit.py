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
from linx_shared.models.application import Application
from linx_shared.models.tenant_quota import QUOTA_API_REQUESTS_PER_DAY
from linx_shared.models.usage import USAGE_API_REQUESTS
from sqlalchemy.orm import Session

from control_api.auth import get_external_app_credential
from control_api.services import metering
from control_api.services.plan_limits import (
    apply_usage_warning_header,
    check_plan_limit,
)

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
    O limite diário de requisições do plano é checado antes do handler;
    requisição rejeitada por limite não soma uso.
    """
    application = db.get(Application, credential.application_id)
    tenant_id = application.tenant_id if application is not None else None
    app_id = application.id if application is not None else None
    if tenant_id is not None and app_id is not None:
        warning = check_plan_limit(
            db,
            tenant_id,
            QUOTA_API_REQUESTS_PER_DAY,
            delta=1,
            app_id=app_id,
        )
        # Header precisa ser definido antes de a resposta começar a ser
        # enviada; o teardown de dependency com yield roda depois do envio.
        apply_usage_warning_header(response, warning)
    started = time.perf_counter()
    status_code: int | None = None
    try:
        yield
    except HTTPException as exc:
        status_code = exc.status_code
        raise
    finally:
        resolved_status = status_code or _status_code(request, response)
        db.add(
            ApiRequestLog(
                credential_id=credential.id,
                application_id=credential.application_id,
                method=request.method,
                path=request.url.path,
                status_code=resolved_status,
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
            logger.warning("failed to persist external api audit log: %s", exc)
        if tenant_id is not None and resolved_status < 400:
            request_key = (
                request.headers.get("x-request-id")
                or request.headers.get("x-linx-request-id")
                or str(uuid.uuid4())
            )
            metering.record_usage(
                tenant_id=tenant_id,
                app_id=credential.application_id,
                metric=USAGE_API_REQUESTS,
                delta=1,
                event_id=f"api_request:{request_key}",
            )
