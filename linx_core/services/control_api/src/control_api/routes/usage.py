"""Rotas de relatório/billing mínimo, export e plano (#457).

- ``GET /api/v1/tenant/{tenant_id}/usage`` — JWT admin/tenant read ou service.
- ``GET /api/v1/tenant/{tenant_id}/usage/export`` — export JSONL/CSV
  auditado (admin do tenant/service).
- ``GET /api/v1/admin/billing/usage`` — admin global ou service token.
- ``GET /api/v1/admin/billing/usage/export`` — idem, auditado.
- ``PATCH /api/v1/admin/tenants/{tenant_id}/plan`` — troca de plano
  canônico auditada; vale imediatamente, sem recálculo retroativo.
- ``POST /internal/v1/applications/{app_id}/usage-events`` — callback interno
  do telemetry_edge (entregas de webhook criadas) autenticado por edge token.

Não há preços/pró-rata: o relatório devolve quantidades, limites, percentual
e excedente.
"""

from __future__ import annotations

import csv
import io
import json
import re
import uuid
from collections.abc import Iterator
from datetime import date, datetime, timedelta
from typing import Any, Literal

from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
    Query,
    status,
)
from fastapi.responses import StreamingResponse
from linx_shared.db.base import get_db
from linx_shared.logging import get_request_id
from linx_shared.models.application import Application
from linx_shared.models.tenant import Tenant
from linx_shared.models.usage import USAGE_METRICS, UsageDaily
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from control_api.auth import get_current_principal, require_admin
from control_api.authorization import ensure_tenant_access
from control_api.models import AuditLog  # noqa: F401 - metadata ordering
from control_api.require_scope import APP_ID_HEADER, require_edge_token
from control_api.services import metering
from control_api.services.audit_service import (
    actor_from_principal,
    record_audit,
)
from control_api.services.plan_limits import (
    limit_view_for_day,
    normalize_plan,
    resolve_tenant_plan,
)

router = APIRouter(prefix="/api/v1", tags=["Usage"])
internal_router = APIRouter(
    prefix="/internal/v1",
    tags=["Internal"],
    dependencies=[Depends(require_edge_token)],
)

MAX_EXPORT_LIMIT = 10_000
MAX_PERIOD_DAYS = 366
CSV_COLUMNS = ("day", "tenant_id", "app_id", "metric", "value")
_PERIOD_RE = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")


class UsageLimitView(BaseModel):
    resource: str
    metric: str
    plan: str
    limit: int
    current: int
    percent: float | None
    warning: bool
    exceeded: bool
    day: date


class UsageAppView(BaseModel):
    app_id: uuid.UUID
    metrics: dict[str, int]


class TenantUsageResponse(BaseModel):
    tenant_id: uuid.UUID
    plan: str
    day_from: date
    day_to: date
    totals: dict[str, int]
    by_app: list[UsageAppView]
    limits: list[UsageLimitView]


class AdminUsageResponse(BaseModel):
    day_from: date
    day_to: date
    tenants: list[TenantUsageResponse]


class TenantPlanUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plan: Literal["free", "standard", "pro"]


class TenantPlanResponse(BaseModel):
    tenant_id: uuid.UUID
    plan: str
    previous_plan: str


class InternalUsageEventRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: str = Field(min_length=1, max_length=200)
    metric: str = Field(min_length=1, max_length=32)
    delta: int = Field(ge=1)


class InternalUsageEventResponse(BaseModel):
    accepted: bool = True
    recorded: bool


def _bad_request(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        detail=detail,
    )


def _resolve_period(
    period: str | None,
    from_date: date | None,
    to_date: date | None,
    *,
    now: datetime | None = None,
) -> tuple[date, date]:
    if period is not None and (from_date is not None or to_date is not None):
        raise _bad_request("period cannot be combined with from/to")
    if period is not None:
        match = _PERIOD_RE.fullmatch(period.strip())
        if match is None:
            raise _bad_request("period must use YYYY-MM")
        year = int(match.group(1))
        month = int(match.group(2))
        day_from = date(year, month, 1)
        if month == 12:
            next_month = date(year + 1, 1, 1)
        else:
            next_month = date(year, month + 1, 1)
        day_to = next_month - timedelta(days=1)
        return day_from, day_to
    if from_date is not None or to_date is not None:
        if from_date is None or to_date is None:
            raise _bad_request("from and to must be provided together")
        day_from, day_to = from_date, to_date
    else:
        today = metering.utc_day(now)
        day_from = today.replace(day=1)
        if today.month == 12:
            next_month = date(today.year + 1, 1, 1)
        else:
            next_month = date(today.year, today.month + 1, 1)
        day_to = next_month - timedelta(days=1)
    if day_to < day_from:
        raise _bad_request("until must be greater than or equal to since")
    if day_to - day_from > timedelta(days=MAX_PERIOD_DAYS):
        raise _bad_request(
            f"usage window must be at most {MAX_PERIOD_DAYS} days"
        )
    return day_from, day_to


def _validate_metric(metric: str | None) -> str | None:
    if metric is not None and metric not in USAGE_METRICS:
        raise _bad_request("Unknown usage metric")
    return metric


def _tenant_or_404(db: Session, tenant_id: uuid.UUID) -> Tenant:
    tenant = db.get(Tenant, tenant_id)
    if tenant is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tenant not found!",
        )
    return tenant


def _app_filter(
    db: Session, tenant_id: uuid.UUID, app_id: uuid.UUID | None
) -> uuid.UUID | None:
    if app_id is None:
        return None
    application = db.get(Application, app_id)
    if application is None or application.tenant_id != tenant_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Application not found!",
        )
    return app_id


def _build_tenant_usage(
    db: Session,
    tenant: Tenant,
    *,
    day_from: date,
    day_to: date,
    app_id: uuid.UUID | None = None,
    metric: str | None = None,
    now: datetime | None = None,
) -> TenantUsageResponse:
    _app_filter(db, tenant.id, app_id)
    totals, by_app = metering.summarize_usage(
        db,
        tenant_id=tenant.id,
        day_from=day_from,
        day_to=day_to,
        app_id=app_id,
        metric=metric,
    )
    if metric is not None:
        totals = {metric: totals.get(metric, 0)}
    ordered_totals = {
        name: int(totals.get(name, 0))
        for name in USAGE_METRICS
        if name in totals
    }
    apps = [
        UsageAppView(app_id=app_uuid, metrics=values)
        for app_uuid, values in sorted(
            by_app.items(), key=lambda item: str(item[0])
        )
    ]
    limits = [
        UsageLimitView(**item)
        for item in limit_view_for_day(db, tenant, now=now)
        if metric is None or item["metric"] == metric
    ]
    return TenantUsageResponse(
        tenant_id=tenant.id,
        plan=resolve_tenant_plan(tenant),
        day_from=day_from,
        day_to=day_to,
        totals=ordered_totals,
        by_app=apps,
        limits=limits,
    )


@router.get(
    "/tenant/{tenant_id}/usage",
    status_code=status.HTTP_200_OK,
    response_model=TenantUsageResponse,
)
def get_tenant_usage(
    tenant_id: uuid.UUID,
    period: str | None = Query(default=None),
    from_date: date | None = Query(default=None, alias="from"),
    to_date: date | None = Query(default=None, alias="to"),
    app_id: uuid.UUID | None = Query(default=None),
    metric: str | None = Query(default=None),
    db: Session = Depends(get_db),
    principal: dict[str, Any] | None = Depends(get_current_principal),
) -> TenantUsageResponse:
    tenant = _tenant_or_404(db, tenant_id)
    ensure_tenant_access(principal, tenant.id)
    _validate_metric(metric)
    day_from, day_to = _resolve_period(period, from_date, to_date)
    return _build_tenant_usage(
        db,
        tenant,
        day_from=day_from,
        day_to=day_to,
        app_id=app_id,
        metric=metric,
    )


def _export_rows(
    db: Session,
    *,
    tenant_id: uuid.UUID | None,
    day_from: date,
    day_to: date,
    app_id: uuid.UUID | None,
    metric: str | None,
    limit: int,
) -> list[UsageDaily]:
    query = select(UsageDaily).where(
        UsageDaily.day >= day_from,
        UsageDaily.day <= day_to,
    )
    if tenant_id is not None:
        query = query.where(UsageDaily.tenant_id == tenant_id)
    if app_id is not None:
        query = query.where(UsageDaily.app_id == app_id)
    if metric is not None:
        query = query.where(UsageDaily.metric == metric)
    return list(
        db.scalars(
            query.order_by(
                UsageDaily.day,
                UsageDaily.tenant_id,
                UsageDaily.app_id,
                UsageDaily.metric,
            ).limit(limit)
        ).all()
    )


def _stream_usage_export(
    *,
    rows: list[UsageDaily],
    export_format: Literal["jsonl", "csv"],
    audit_context: dict[str, Any],
) -> Iterator[str]:
    count = 0
    try:
        if export_format == "csv":
            buffer = io.StringIO()
            writer = csv.writer(buffer)
            writer.writerow(CSV_COLUMNS)
            yield buffer.getvalue()
            buffer.seek(0)
            buffer.truncate(0)
        for row in rows:
            count += 1
            payload = {
                "day": row.day.isoformat(),
                "tenant_id": str(row.tenant_id),
                "app_id": str(row.app_id),
                "metric": row.metric,
                "value": int(row.value),
            }
            if export_format == "csv":
                buffer = io.StringIO()
                writer = csv.writer(buffer)
                writer.writerow([payload[column] for column in CSV_COLUMNS])
                yield buffer.getvalue()
            else:
                yield json.dumps(
                    payload, ensure_ascii=False, separators=(",", ":")
                ) + "\n"
    finally:
        record_audit(
            tenant_id=audit_context["tenant_id"],
            actor=audit_context["actor"],
            action="export",
            resource_type="usage",
            resource_id=audit_context["resource_id"],
            delta={
                "format": export_format,
                "limit": audit_context["limit"],
                "rows": count,
                "since": audit_context["since"],
                "until": audit_context["until"],
                "filters": audit_context["filters"],
            },
            request_id=audit_context.get("request_id"),
        )


def _usage_export_response(
    *,
    db: Session,
    tenant_id: uuid.UUID | None,
    since: date,
    until: date,
    limit: int,
    export_format: Literal["jsonl", "csv"],
    app_id: uuid.UUID | None,
    metric: str | None,
    actor,
    request_id: str | None,
    filename: str,
) -> StreamingResponse:
    day_from, day_to = _resolve_period(None, since, until)
    _validate_metric(metric)
    if tenant_id is not None:
        _app_filter(db, tenant_id, app_id)
    rows = _export_rows(
        db,
        tenant_id=tenant_id,
        day_from=day_from,
        day_to=day_to,
        app_id=app_id,
        metric=metric,
        limit=limit,
    )
    audit_context = {
        "tenant_id": tenant_id,
        "resource_id": str(tenant_id) if tenant_id else None,
        "actor": actor,
        "request_id": request_id or get_request_id(),
        "since": day_from.isoformat(),
        "until": day_to.isoformat(),
        "limit": limit,
        "format": export_format,
        "filters": {
            "app_id": str(app_id) if app_id else None,
            "metric": metric,
        },
    }
    suffix = "csv" if export_format == "csv" else "jsonl"
    media_type = (
        "text/csv; charset=utf-8"
        if export_format == "csv"
        else "application/x-ndjson; charset=utf-8"
    )
    return StreamingResponse(
        _stream_usage_export(
            rows=rows,
            export_format=export_format,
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
    "/tenant/{tenant_id}/usage/export",
    status_code=status.HTTP_200_OK,
)
def export_tenant_usage(
    tenant_id: uuid.UUID,
    since: date = Query(...),
    until: date = Query(...),
    limit: int = Query(..., ge=1, le=MAX_EXPORT_LIMIT),
    export_format: Literal["jsonl", "csv"] = Query(
        default="jsonl", alias="format"
    ),
    app_id: uuid.UUID | None = Query(default=None),
    metric: str | None = Query(default=None),
    db: Session = Depends(get_db),
    principal: dict[str, Any] | None = Depends(get_current_principal),
) -> StreamingResponse:
    tenant = _tenant_or_404(db, tenant_id)
    ensure_tenant_access(principal, tenant.id, write=True)
    return _usage_export_response(
        db=db,
        tenant_id=tenant.id,
        since=since,
        until=until,
        limit=limit,
        export_format=export_format,
        app_id=app_id,
        metric=metric,
        actor=actor_from_principal(principal),
        request_id=get_request_id(),
        filename=f"usage-{tenant.id}",
    )


@router.get(
    "/admin/billing/usage",
    status_code=status.HTTP_200_OK,
    response_model=AdminUsageResponse,
)
def get_admin_usage(
    tenant_id: uuid.UUID | None = Query(default=None),
    period: str | None = Query(default=None),
    from_date: date | None = Query(default=None, alias="from"),
    to_date: date | None = Query(default=None, alias="to"),
    app_id: uuid.UUID | None = Query(default=None),
    metric: str | None = Query(default=None),
    db: Session = Depends(get_db),
    _principal: dict[str, Any] | None = Depends(require_admin),
) -> AdminUsageResponse:
    _validate_metric(metric)
    day_from, day_to = _resolve_period(period, from_date, to_date)
    if tenant_id is not None:
        tenants = [_tenant_or_404(db, tenant_id)]
        _app_filter(db, tenant_id, app_id)
    else:
        if app_id is not None:
            raise _bad_request("app_id requires tenant_id")
        tenants = list(
            db.scalars(select(Tenant).order_by(Tenant.created_at, Tenant.id))
        )
    return AdminUsageResponse(
        day_from=day_from,
        day_to=day_to,
        tenants=[
            _build_tenant_usage(
                db,
                tenant,
                day_from=day_from,
                day_to=day_to,
                app_id=app_id if tenant.id == tenant_id else None,
                metric=metric,
            )
            for tenant in tenants
        ],
    )


@router.get(
    "/admin/billing/usage/export",
    status_code=status.HTTP_200_OK,
)
def export_admin_usage(
    since: date = Query(...),
    until: date = Query(...),
    limit: int = Query(..., ge=1, le=MAX_EXPORT_LIMIT),
    export_format: Literal["jsonl", "csv"] = Query(
        default="jsonl", alias="format"
    ),
    tenant_id: uuid.UUID | None = Query(default=None),
    app_id: uuid.UUID | None = Query(default=None),
    metric: str | None = Query(default=None),
    db: Session = Depends(get_db),
    principal: dict[str, Any] | None = Depends(require_admin),
) -> StreamingResponse:
    if tenant_id is not None:
        _tenant_or_404(db, tenant_id)
    elif app_id is not None:
        raise _bad_request("app_id requires tenant_id")
    return _usage_export_response(
        db=db,
        tenant_id=tenant_id,
        since=since,
        until=until,
        limit=limit,
        export_format=export_format,
        app_id=app_id,
        metric=metric,
        actor=actor_from_principal(principal),
        request_id=get_request_id(),
        filename="usage-admin",
    )


@router.patch(
    "/admin/tenants/{tenant_id}/plan",
    status_code=status.HTTP_200_OK,
    response_model=TenantPlanResponse,
)
def update_tenant_plan(
    tenant_id: uuid.UUID,
    payload: TenantPlanUpdate,
    db: Session = Depends(get_db),
    principal: dict[str, Any] | None = Depends(require_admin),
) -> TenantPlanResponse:
    tenant = db.get(Tenant, tenant_id, with_for_update=True)
    if tenant is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tenant not found!",
        )
    previous = resolve_tenant_plan(tenant)
    new_plan = normalize_plan(payload.plan)
    tenant.plan = new_plan
    tags = dict(tenant.tags or {})
    tags["plan"] = new_plan
    tenant.tags = tags
    db.commit()
    db.refresh(tenant)
    record_audit(
        tenant_id=tenant.id,
        actor=actor_from_principal(principal),
        action="plan_change",
        resource_type="tenant",
        resource_id=tenant.id,
        delta={"from": previous, "to": new_plan, "plan": new_plan},
    )
    return TenantPlanResponse(
        tenant_id=tenant.id,
        plan=new_plan,
        previous_plan=previous,
    )


@internal_router.post(
    "/applications/{app_id}/usage-events",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=InternalUsageEventResponse,
)
def ingest_internal_usage_event(
    app_id: uuid.UUID,
    payload: InternalUsageEventRequest,
    db: Session = Depends(get_db),
    x_linx_app_id: str | None = Header(default=None, alias=APP_ID_HEADER),
) -> InternalUsageEventResponse:
    if x_linx_app_id is not None:
        try:
            if uuid.UUID(x_linx_app_id) != app_id:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Application not found!",
                )
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Application not found!",
            ) from exc
    application = db.get(Application, app_id)
    if application is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Application not found!",
        )
    if payload.metric not in USAGE_METRICS:
        raise _bad_request("Unknown usage metric")
    if payload.metric in metering.USAGE_GAUGE_METRICS:
        raise _bad_request("Gauge metric cannot be recorded as event delta")
    recorded = metering.record_usage(
        tenant_id=application.tenant_id,
        app_id=application.id,
        metric=payload.metric,
        delta=payload.delta,
        event_id=payload.event_id,
    )
    return InternalUsageEventResponse(recorded=recorded)
