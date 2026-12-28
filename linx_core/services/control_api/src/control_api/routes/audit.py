"""Rotas de consulta e exportação da trilha de auditoria (#450).

- Tenant: admin do tenant ou admin global (``ensure_tenant_access`` write).
- Admin global: ``require_admin`` (admin global ou service token).
- Listagem paginada por cursor estável ``(created_at, id)`` DESC.
- Export JSONL/CSV streaming, com filtros obrigatórios ``since``/``until``,
  janela máxima e limite; nunca carrega o resultado inteiro em memória.
"""

from __future__ import annotations

import base64
import csv
import io
import json
import uuid
from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from linx_shared.db.base import get_db
from linx_shared.logging import get_request_id
from pydantic import BaseModel, ConfigDict
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from control_api.auth import (
    get_current_principal,
    require_admin,
)
from control_api.authorization import ensure_tenant_access
from control_api.models import AuditLog
from control_api.services.audit_service import (
    Actor,
    actor_from_principal,
    export_record_json,
    record_audit,
)

router = APIRouter(prefix="/api/v1", tags=["Audit"])

MAX_LIMIT = 200
MAX_EXPORT_LIMIT = 10_000
MAX_EXPORT_WINDOW_DAYS = 366
CSV_COLUMNS = (
    "id",
    "tenant_id",
    "actor_type",
    "actor_id",
    "action",
    "resource_type",
    "resource_id",
    "request_id",
    "delta",
    "created_at",
)


class AuditLogResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    tenant_id: uuid.UUID | None
    actor_type: str
    actor_id: str
    action: str
    resource_type: str
    resource_id: str | None
    request_id: str | None
    delta: dict[str, Any]
    created_at: datetime


class AuditLogPage(BaseModel):
    items: list[AuditLogResponse]
    next_cursor: str | None


def _encode_cursor(record: AuditLog) -> str:
    raw = f"{record.created_at.isoformat()}|{record.id}".encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_cursor(cursor: str) -> tuple[datetime, int]:
    try:
        padding = "=" * (-len(cursor) % 4)
        raw = base64.urlsafe_b64decode(cursor + padding).decode()
        timestamp, record_id = raw.rsplit("|", 1)
        parsed = datetime.fromisoformat(timestamp)
        if parsed.tzinfo is None:
            raise ValueError("cursor timestamp must be timezone aware")
        return parsed, int(record_id)
    except (ValueError, TypeError, UnicodeDecodeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Invalid cursor",
        ) from exc


def _validate_period(
    since: datetime | None, until: datetime | None, *, required: bool
) -> None:
    if required and (since is None or until is None):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="since and until are required",
        )
    for name, value in (("since", since), ("until", until)):
        if value is not None and value.tzinfo is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"{name} must include a timezone offset",
            )
    if since is not None and until is not None:
        if until < since:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="until must be greater than or equal to since",
            )
        if until - since > timedelta(days=MAX_EXPORT_WINDOW_DAYS):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=(
                    "Audit export window must be at most "
                    f"{MAX_EXPORT_WINDOW_DAYS} days"
                ),
            )


def _build_query(
    *,
    tenant_id: uuid.UUID | None,
    actor_type: str | None,
    actor_id: str | None,
    action: str | None,
    resource_type: str | None,
    resource_id: str | None,
    request_id: str | None,
    since: datetime | None,
    until: datetime | None,
):
    query = select(AuditLog)
    if tenant_id is not None:
        query = query.where(AuditLog.tenant_id == tenant_id)
    if actor_type:
        query = query.where(AuditLog.actor_type == actor_type)
    if actor_id:
        query = query.where(AuditLog.actor_id == actor_id)
    if action:
        query = query.where(AuditLog.action == action)
    if resource_type:
        query = query.where(AuditLog.resource_type == resource_type)
    if resource_id:
        query = query.where(AuditLog.resource_id == resource_id)
    if request_id:
        query = query.where(AuditLog.request_id == request_id)
    if since is not None:
        query = query.where(AuditLog.created_at >= since)
    if until is not None:
        query = query.where(AuditLog.created_at <= until)
    return query


def _list_events(
    db: Session,
    *,
    tenant_id: uuid.UUID | None,
    actor_type: str | None,
    actor_id: str | None,
    action: str | None,
    resource_type: str | None,
    resource_id: str | None,
    request_id: str | None,
    since: datetime | None,
    until: datetime | None,
    cursor: str | None,
    limit: int,
) -> AuditLogPage:
    _validate_period(since, until, required=False)
    query = _build_query(
        tenant_id=tenant_id,
        actor_type=actor_type,
        actor_id=actor_id,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        request_id=request_id,
        since=since,
        until=until,
    )
    if cursor is not None:
        cursor_created_at, cursor_id = _decode_cursor(cursor)
        query = query.where(
            or_(
                AuditLog.created_at < cursor_created_at,
                and_(
                    AuditLog.created_at == cursor_created_at,
                    AuditLog.id < cursor_id,
                ),
            )
        )
    rows = list(
        db.scalars(
            query.order_by(
                AuditLog.created_at.desc(), AuditLog.id.desc()
            ).limit(limit + 1)
        ).all()
    )
    has_more = len(rows) > limit
    items = rows[:limit]
    next_cursor = _encode_cursor(items[-1]) if has_more and items else None
    return AuditLogPage(
        items=[AuditLogResponse.model_validate(row) for row in items],
        next_cursor=next_cursor,
    )


def _stream_export(
    db: Session,
    *,
    query,
    export_format: Literal["jsonl", "csv"],
    limit: int,
    audit_context: dict[str, Any],
) -> Iterator[str]:
    row_count = 0
    try:
        if export_format == "csv":
            buffer = io.StringIO()
            writer = csv.writer(buffer)
            writer.writerow(CSV_COLUMNS)
            yield buffer.getvalue()
            buffer.seek(0)
            buffer.truncate(0)

        result = db.scalars(
            query.order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
            .limit(limit)
            .execution_options(yield_per=500, stream_results=True)
        )
        for record in result:
            row_count += 1
            if export_format == "csv":
                payload = json.loads(export_record_json(record))
                row: list[Any] = []
                for column in CSV_COLUMNS:
                    value = payload.get(column)
                    if value is None:
                        row.append("")
                    elif isinstance(value, (dict, list)):
                        row.append(json.dumps(value, ensure_ascii=False))
                    else:
                        row.append(value)
                buffer = io.StringIO()
                writer = csv.writer(buffer)
                writer.writerow(row)
                yield buffer.getvalue()
            else:
                yield export_record_json(record) + "\n"
    finally:
        record_audit(
            tenant_id=audit_context["tenant_id"],
            actor=audit_context["actor"],
            action="export",
            resource_type="audit_log",
            resource_id=None,
            delta={
                "format": export_format,
                "limit": limit,
                "rows": row_count,
                "since": audit_context["since"],
                "until": audit_context["until"],
                "filters": audit_context["filters"],
            },
            request_id=audit_context.get("request_id"),
        )


def _export_response(
    *,
    db: Session,
    query,
    export_format: Literal["jsonl", "csv"],
    limit: int,
    audit_context: dict[str, Any],
    filename: str,
) -> StreamingResponse:
    suffix = "csv" if export_format == "csv" else "jsonl"
    media_type = (
        "text/csv; charset=utf-8"
        if export_format == "csv"
        else "application/x-ndjson; charset=utf-8"
    )
    return StreamingResponse(
        _stream_export(
            db,
            query=query,
            export_format=export_format,
            limit=limit,
            audit_context=audit_context,
        ),
        media_type=media_type,
        headers={
            "Content-Disposition": (
                f'attachment; filename="{filename}.{suffix}"'
            ),
            "Cache-Control": "no-store",
        },
    )


@router.get(
    "/tenant/{tenant_id}/audit",
    status_code=status.HTTP_200_OK,
    response_model=AuditLogPage,
)
def list_tenant_audit(
    tenant_id: uuid.UUID,
    actor_type: str | None = None,
    actor_id: str | None = None,
    action: str | None = None,
    resource_type: str | None = None,
    resource_id: str | None = None,
    request_id: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    cursor: str | None = None,
    limit: int = Query(default=50, ge=1, le=MAX_LIMIT),
    db: Session = Depends(get_db),
    principal: dict[str, Any] | None = Depends(get_current_principal),
) -> AuditLogPage:
    ensure_tenant_access(principal, tenant_id, write=True)
    return _list_events(
        db,
        tenant_id=tenant_id,
        actor_type=actor_type,
        actor_id=actor_id,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        request_id=request_id,
        since=since,
        until=until,
        cursor=cursor,
        limit=limit,
    )


@router.get(
    "/tenant/{tenant_id}/audit/export",
    status_code=status.HTTP_200_OK,
)
def export_tenant_audit(
    tenant_id: uuid.UUID,
    since: datetime = Query(...),
    until: datetime = Query(...),
    limit: int = Query(..., ge=1, le=MAX_EXPORT_LIMIT),
    export_format: Literal["jsonl", "csv"] = Query(
        default="jsonl", alias="format"
    ),
    actor_type: str | None = None,
    actor_id: str | None = None,
    action: str | None = None,
    resource_type: str | None = None,
    resource_id: str | None = None,
    request_id: str | None = None,
    db: Session = Depends(get_db),
    principal: dict[str, Any] | None = Depends(get_current_principal),
) -> StreamingResponse:
    ensure_tenant_access(principal, tenant_id, write=True)
    _validate_period(since, until, required=True)
    query = _build_query(
        tenant_id=tenant_id,
        actor_type=actor_type,
        actor_id=actor_id,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        request_id=request_id,
        since=since,
        until=until,
    )
    actor = actor_from_principal(principal)
    if actor.type == "service" and principal is None:
        actor = Actor("service", "service-token")
    audit_context = {
        "tenant_id": tenant_id,
        "actor": actor,
        "request_id": get_request_id(),
        "since": since.isoformat(),
        "until": until.isoformat(),
        "limit": limit,
        "format": export_format,
        "filters": {
            "actor_type": actor_type,
            "actor_id": actor_id,
            "action": action,
            "resource_type": resource_type,
            "resource_id": resource_id,
            "request_id": request_id,
        },
    }
    return _export_response(
        db=db,
        query=query,
        export_format=export_format,
        limit=limit,
        audit_context=audit_context,
        filename=f"audit-{tenant_id}",
    )


@router.get(
    "/admin/audit",
    status_code=status.HTTP_200_OK,
    response_model=AuditLogPage,
)
def list_admin_audit(
    tenant_id: uuid.UUID | None = None,
    actor_type: str | None = None,
    actor_id: str | None = None,
    action: str | None = None,
    resource_type: str | None = None,
    resource_id: str | None = None,
    request_id: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    cursor: str | None = None,
    limit: int = Query(default=50, ge=1, le=MAX_LIMIT),
    db: Session = Depends(get_db),
    _principal: dict[str, Any] | None = Depends(require_admin),
) -> AuditLogPage:
    return _list_events(
        db,
        tenant_id=tenant_id,
        actor_type=actor_type,
        actor_id=actor_id,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        request_id=request_id,
        since=since,
        until=until,
        cursor=cursor,
        limit=limit,
    )


@router.get(
    "/admin/audit/export",
    status_code=status.HTTP_200_OK,
)
def export_admin_audit(
    since: datetime = Query(...),
    until: datetime = Query(...),
    limit: int = Query(..., ge=1, le=MAX_EXPORT_LIMIT),
    export_format: Literal["jsonl", "csv"] = Query(
        default="jsonl", alias="format"
    ),
    tenant_id: uuid.UUID | None = None,
    actor_type: str | None = None,
    actor_id: str | None = None,
    action: str | None = None,
    resource_type: str | None = None,
    resource_id: str | None = None,
    request_id: str | None = None,
    db: Session = Depends(get_db),
    principal: dict[str, Any] | None = Depends(require_admin),
) -> StreamingResponse:
    _validate_period(since, until, required=True)
    query = _build_query(
        tenant_id=tenant_id,
        actor_type=actor_type,
        actor_id=actor_id,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        request_id=request_id,
        since=since,
        until=until,
    )
    audit_context = {
        "tenant_id": tenant_id,
        "actor": actor_from_principal(principal),
        "request_id": get_request_id(),
        "since": since.isoformat(),
        "until": until.isoformat(),
        "limit": limit,
        "format": export_format,
        "filters": {
            "tenant_id": str(tenant_id) if tenant_id else None,
            "actor_type": actor_type,
            "actor_id": actor_id,
            "action": action,
            "resource_type": resource_type,
            "resource_id": resource_id,
            "request_id": request_id,
        },
    }
    return _export_response(
        db=db,
        query=query,
        export_format=export_format,
        limit=limit,
        audit_context=audit_context,
        filename="audit-admin",
    )
