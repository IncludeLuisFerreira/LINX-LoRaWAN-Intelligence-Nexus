"""Planos canônicos e limites base por tenant (#457).

Planos: ``free | standard | pro`` (sem enterprise), persistidos em
``tenant.plan`` e espelhados em ``tenant.tags["plan"]`` para o contrato de
retenção. Não há preços/pró-rata: apenas quantidades e limites; a mudança de
plano vale imediatamente para as checagens e nunca recalcula o uso diário já
registrado.

Precedência de limite:
- override explícito em ``tenant_quota`` (ex.: ``devices``,
  ``uplinks_per_day``) quando existir;
- caso contrário, o limite base do plano do tenant.

Bloqueio: ``429 plan_limit_exceeded`` quando o recurso/evento novo passaria
do limite. Recursos existentes nunca são apagados (grandfathering): se o
tenant já está acima do limite após downgrade, apenas novas entradas/eventos
são bloqueados.

Aviso: a partir de 80% do limite, a resposta REST elegível recebe o header
``X-Usage-Warning`` e é registrado (uma vez por tenant/recurso/dia) o evento
de auditoria ``usage.threshold_warning``.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse
from linx_shared.models.application import Application
from linx_shared.models.device import Device
from linx_shared.models.tenant import Tenant
from linx_shared.models.tenant_quota import (
    QUOTA_API_REQUESTS_PER_DAY,
    QUOTA_DEVICES,
    QUOTA_DOWNLINKS_PER_DAY,
    QUOTA_STORAGE_BYTES,
    QUOTA_UPLINKS_PER_DAY,
    QUOTA_WEBHOOK_DELIVERIES_PER_DAY,
    TenantQuota,
)
from linx_shared.models.usage import (
    USAGE_API_REQUESTS,
    USAGE_DEVICES,
    USAGE_DOWNLINKS,
    USAGE_STORAGE_BYTES,
    USAGE_UPLINKS,
    USAGE_WEBHOOK_DELIVERIES,
)
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from control_api.services import metering
from control_api.services.audit_service import record_audit, system_actor

PLANS: tuple[str, ...] = ("free", "standard", "pro")
DEFAULT_PLAN = "free"
WARNING_THRESHOLD_PERCENT = 80
USAGE_WARNING_HEADER = "X-Usage-Warning"

PLAN_LIMITS: dict[str, dict[str, int]] = {
    "free": {
        QUOTA_DEVICES: 10,
        QUOTA_UPLINKS_PER_DAY: 1_000,
        QUOTA_DOWNLINKS_PER_DAY: 100,
        QUOTA_API_REQUESTS_PER_DAY: 10_000,
        QUOTA_WEBHOOK_DELIVERIES_PER_DAY: 1_000,
        QUOTA_STORAGE_BYTES: 10 * 1024 * 1024,
    },
    "standard": {
        QUOTA_DEVICES: 100,
        QUOTA_UPLINKS_PER_DAY: 100_000,
        QUOTA_DOWNLINKS_PER_DAY: 10_000,
        QUOTA_API_REQUESTS_PER_DAY: 100_000,
        QUOTA_WEBHOOK_DELIVERIES_PER_DAY: 50_000,
        QUOTA_STORAGE_BYTES: 1024 * 1024 * 1024,
    },
    "pro": {
        QUOTA_DEVICES: 1_000,
        QUOTA_UPLINKS_PER_DAY: 1_000_000,
        QUOTA_DOWNLINKS_PER_DAY: 100_000,
        QUOTA_API_REQUESTS_PER_DAY: 1_000_000,
        QUOTA_WEBHOOK_DELIVERIES_PER_DAY: 500_000,
        QUOTA_STORAGE_BYTES: 10 * 1024 * 1024 * 1024,
    },
}

LIMIT_RESOURCE_METRICS: dict[str, str] = {
    QUOTA_DEVICES: USAGE_DEVICES,
    QUOTA_UPLINKS_PER_DAY: USAGE_UPLINKS,
    QUOTA_DOWNLINKS_PER_DAY: USAGE_DOWNLINKS,
    QUOTA_API_REQUESTS_PER_DAY: USAGE_API_REQUESTS,
    QUOTA_WEBHOOK_DELIVERIES_PER_DAY: USAGE_WEBHOOK_DELIVERIES,
    QUOTA_STORAGE_BYTES: USAGE_STORAGE_BYTES,
}
DAILY_LIMIT_RESOURCES: frozenset[str] = frozenset(
    {
        QUOTA_UPLINKS_PER_DAY,
        QUOTA_DOWNLINKS_PER_DAY,
        QUOTA_API_REQUESTS_PER_DAY,
        QUOTA_WEBHOOK_DELIVERIES_PER_DAY,
    }
)

PLAN_LIMIT_RESPONSES: dict[int | str, dict[str, Any]] = {
    429: {
        "description": (
            "Limite do plano excedido (plan_limit_exceeded, sem "
            "Retry-After)."
        ),
        "content": {
            "application/json": {
                "example": {
                    "code": "plan_limit_exceeded",
                    "resource": "uplinks_per_day",
                    "limit": 1000,
                    "current": 1000,
                    "plan": "free",
                }
            }
        },
    }
}


class PlanLimitError(Exception):
    """Bloqueio por limite de plano com corpo JSON fixo."""

    def __init__(
        self,
        *,
        resource: str,
        limit: int,
        current: int,
        plan: str,
        status_code: int = 429,
        code: str = "plan_limit_exceeded",
    ) -> None:
        self.status_code = status_code
        self.code = code
        self.resource = resource
        self.limit = int(limit)
        self.current = int(current)
        self.plan = plan
        self.headers: dict[str, str] = {}
        self.body = {
            "code": code,
            "resource": resource,
            "limit": self.limit,
            "current": self.current,
            "plan": plan,
        }
        super().__init__(f"{code}: {resource}")


def plan_limit_exception_handler(
    _request: Request, exc: PlanLimitError
) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content=exc.body,
        headers=exc.headers,
    )


def normalize_plan(value: object) -> str:
    """Normaliza para o plano canônico; ausente/desconhecido -> free."""
    if isinstance(value, str):
        cleaned = value.strip().lower()
        if cleaned in PLANS:
            return cleaned
    return DEFAULT_PLAN


def resolve_tenant_plan(tenant: Tenant | None) -> str:
    if tenant is None:
        return DEFAULT_PLAN
    plan = getattr(tenant, "plan", None)
    if isinstance(plan, str) and plan.strip().lower() in PLANS:
        return plan.strip().lower()
    tags = getattr(tenant, "tags", None)
    if isinstance(tags, dict):
        return normalize_plan(tags.get("plan"))
    return DEFAULT_PLAN


def _quota_override(
    db: Session, tenant_id: uuid.UUID, resource: str
) -> TenantQuota | None:
    return db.scalars(
        select(TenantQuota).where(
            TenantQuota.tenant_id == tenant_id,
            TenantQuota.resource == resource,
        )
    ).one_or_none()


def resolve_plan_limit(db: Session, tenant: Tenant, resource: str) -> int:
    """Limite efetivo para o recurso (override > limite base do plano)."""
    if resource not in LIMIT_RESOURCE_METRICS:
        raise ValueError(f"unsupported plan limit resource: {resource}")
    override = _quota_override(db, tenant.id, resource)
    if override is not None:
        return int(override.limit)
    plan = resolve_tenant_plan(tenant)
    return int(PLAN_LIMITS[plan][resource])


def current_usage_for_limit(
    db: Session,
    tenant_id: uuid.UUID,
    resource: str,
    *,
    now: datetime | None = None,
) -> int:
    """Uso atual do recurso para a checagem de limite do plano."""
    if resource not in LIMIT_RESOURCE_METRICS:
        raise ValueError(f"unsupported plan limit resource: {resource}")
    today = metering.utc_day(now)
    if resource == QUOTA_DEVICES:
        return int(
            db.scalar(
                select(func.count())
                .select_from(Device)
                .join(Application, Device.app_id == Application.id)
                .where(Application.tenant_id == tenant_id)
            )
            or 0
        )
    metric = LIMIT_RESOURCE_METRICS[resource]
    if metric == USAGE_STORAGE_BYTES:
        return metering.latest_storage_gauge(
            db, tenant_id=tenant_id, as_of=today
        )
    return metering.sum_metric_for_day(
        db, tenant_id=tenant_id, metric=metric, day=today
    )


def _record_threshold_warning(
    *,
    db: Session,
    tenant_id: uuid.UUID,
    resource: str,
    metric: str,
    plan: str,
    current: int,
    limit: int,
    day: date,
    app_id: uuid.UUID | None = None,
) -> None:
    event_id = (
        f"warning:{tenant_id}:{resource}:{day.isoformat()}:"
        f"{WARNING_THRESHOLD_PERCENT}"
    )
    first = metering.claim_event_id(
        event_id,
        tenant_id=tenant_id,
        app_id=app_id,
        metric="threshold_warning",
    )
    if not first:
        return
    record_audit(
        tenant_id=tenant_id,
        actor=system_actor("metering"),
        action="usage.threshold_warning",
        resource_type="usage",
        resource_id=resource,
        delta={
            "resource": resource,
            "metric": metric,
            "plan": plan,
            "current": current,
            "limit": limit,
            "threshold_percent": WARNING_THRESHOLD_PERCENT,
            "day": day.isoformat(),
        },
    )


def evaluate_plan_limit(
    db: Session,
    tenant_id: uuid.UUID,
    resource: str,
    *,
    delta: int = 1,
    now: datetime | None = None,
    record_warning: bool = False,
    app_id: uuid.UUID | None = None,
) -> str | None:
    """Valida o recurso e devolve o header de aviso (ou ``None``).

    Levanta ``PlanLimitError`` (429) se ``current + delta`` exceder o limite.
    Com ``delta=0`` serve para calcular o aviso após a operação já aceita.
    """
    tenant = db.get(Tenant, tenant_id)
    if tenant is None:
        # Stubs/ambientes sem tenant não devem quebrar o caminho chamador;
        # em produção o tenant já foi validado antes de chegar aqui.
        return None
    plan = resolve_tenant_plan(tenant)
    limit = resolve_plan_limit(db, tenant, resource)
    current = current_usage_for_limit(db, tenant_id, resource, now=now)
    projected = max(0, current + int(delta))
    if limit <= 0 or projected > limit:
        raise PlanLimitError(
            resource=resource,
            limit=limit,
            current=current,
            plan=plan,
        )
    if limit > 0 and projected * 100 >= limit * WARNING_THRESHOLD_PERCENT:
        percent = int(projected * 100 / limit)
        warning = f"{resource}={projected}/{limit} ({percent}%)"
        if record_warning:
            _record_threshold_warning(
                db=db,
                tenant_id=tenant_id,
                resource=resource,
                metric=LIMIT_RESOURCE_METRICS[resource],
                plan=plan,
                current=projected,
                limit=limit,
                day=metering.utc_day(now),
                app_id=app_id,
            )
        return warning
    return None


def check_plan_limit(
    db: Session,
    tenant_id: uuid.UUID,
    resource: str,
    *,
    delta: int = 1,
    now: datetime | None = None,
    app_id: uuid.UUID | None = None,
) -> str | None:
    """Checa antes de aceitar um novo evento/entrada; devolve aviso 80%."""
    return evaluate_plan_limit(
        db,
        tenant_id,
        resource,
        delta=delta,
        now=now,
        record_warning=True,
        app_id=app_id,
    )


def plan_usage_warning(
    db: Session,
    tenant_id: uuid.UUID,
    resource: str,
    *,
    now: datetime | None = None,
    app_id: uuid.UUID | None = None,
) -> str | None:
    """Aviso pós-operação (delta=0) sem bloquear."""
    try:
        return evaluate_plan_limit(
            db,
            tenant_id,
            resource,
            delta=0,
            now=now,
            record_warning=True,
            app_id=app_id,
        )
    except PlanLimitError:
        return None


def merge_usage_warning(existing: str | None, new: str | None) -> str | None:
    parts: list[str] = []
    for value in (existing, new):
        if not value:
            continue
        for part in value.split(";"):
            cleaned = part.strip()
            if cleaned and cleaned not in parts:
                parts.append(cleaned)
    return "; ".join(parts) if parts else None


def apply_usage_warning_header(response, warning: str | None) -> None:
    if not warning or response is None:
        return
    current = response.headers.get(USAGE_WARNING_HEADER)
    merged = merge_usage_warning(current, warning)
    if merged:
        response.headers[USAGE_WARNING_HEADER] = merged


def limit_view_for_day(
    db: Session,
    tenant: Tenant,
    *,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Visão dos limites efetivos e uso corrente (para relatório)."""
    plan = resolve_tenant_plan(tenant)
    today = metering.utc_day(now or datetime.now(timezone.utc))
    reference = now or datetime.now(timezone.utc)
    views: list[dict[str, Any]] = []
    for resource in LIMIT_RESOURCE_METRICS:
        limit = resolve_plan_limit(db, tenant, resource)
        current = current_usage_for_limit(
            db, tenant.id, resource, now=reference
        )
        percent = round(current * 100 / limit, 2) if limit > 0 else None
        views.append(
            {
                "resource": resource,
                "metric": LIMIT_RESOURCE_METRICS[resource],
                "plan": plan,
                "limit": limit,
                "current": current,
                "percent": percent,
                "warning": (
                    limit > 0
                    and current * 100 >= limit * WARNING_THRESHOLD_PERCENT
                ),
                "exceeded": current > limit or limit <= 0,
                "day": today,
            }
        )
    return views


def days_in_period_bounds(
    day_from: date, day_to: date, *, max_days: int = 366
) -> None:
    if day_to < day_from:
        raise ValueError("until must be greater than or equal to since")
    if day_to - day_from > timedelta(days=max_days):
        raise ValueError(f"period window must be at most {max_days} days")
