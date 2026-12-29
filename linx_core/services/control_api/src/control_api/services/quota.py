"""Quotas por tenant (#444).

O enforcement acontece na camada de serviço, na mesma transação que insere a
linha contabilizada, após ``SELECT ... FOR UPDATE`` na linha do tenant. Isso
cobre rotas JWT, tokens de serviço e chamadas internas sem depender de uma
dependency HTTP.

Precedência:
- ``tenant_quota`` existente é a única verdade do recurso;
- ausência de linha em ``devices``/``gateways`` cai no legado
  ``tenant.max_device_count``/``tenant.max_gateway_count``;
- legado ``0`` e ausência de linha em recursos sem legado são ilimitados;
- ``tenant_quota.limit = 0`` explícito bloqueia com 403 ``feature_disabled``;
- ``tenant_quota.limit > 0`` excedido retorna 429 ``quota_exceeded``.

Os recursos ``downlinks_per_day``, ``uplinks_per_day`` e ``storage_bytes``
existem na tabela para modelagem futura (Fase 2), mas não têm enforcement
nesta fase e a migration não semeia linhas para eles.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse
from linx_shared.models.application import Application
from linx_shared.models.application_instance import ApplicationInstance
from linx_shared.models.device import Device
from linx_shared.models.tenant import Tenant
from linx_shared.models.tenant_quota import (
    QUOTA_APPLICATIONS,
    QUOTA_CONTAINERS,
    QUOTA_DEVICES,
    QUOTA_GATEWAYS,
    TenantQuota,
)
from sqlalchemy import func, select
from sqlalchemy.orm import Session

TENANT_QUOTA_RESPONSES: dict[int | str, dict[str, Any]] = {
    403: {
        "description": (
            "Recurso desabilitado para o tenant/plano "
            "(feature_disabled) ou acesso negado."
        ),
        "content": {
            "application/json": {
                "example": {
                    "code": "feature_disabled",
                    "resource": "devices",
                    "limit": 0,
                    "current": 0,
                }
            }
        },
    },
    429: {
        "description": (
            "Quota numérica excedida (quota_exceeded, sem Retry-After) "
            "ou rate limit do tenant excedido (com Retry-After)."
        ),
        "content": {
            "application/json": {
                "example": {
                    "code": "quota_exceeded",
                    "resource": "applications",
                    "limit": 2,
                    "current": 2,
                }
            }
        },
    },
    503: {
        "description": (
            "Rate limit indisponível (Redis, fail-closed) ou capacidade "
            "de provisionamento esgotada (pool de portas do provisioner)."
        ),
        "content": {
            "application/json": {
                "example": {"detail": "Rate limit unavailable"}
            }
        },
    },
}

COUNTED_RESOURCES = frozenset(
    {
        QUOTA_APPLICATIONS,
        QUOTA_DEVICES,
        QUOTA_GATEWAYS,
        QUOTA_CONTAINERS,
    }
)


class QuotaError(Exception):
    """Erro de quota com corpo JSON fixo e status HTTP."""

    def __init__(
        self,
        *,
        status_code: int,
        code: str,
        resource: str,
        limit: int,
        current: int,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.status_code = status_code
        self.code = code
        self.resource = resource
        self.limit = limit
        self.current = current
        self.headers = headers or {}
        self.body = {
            "code": code,
            "resource": resource,
            "limit": limit,
            "current": current,
        }
        super().__init__(f"{code}: {resource}")


def quota_exception_handler(
    _request: Request, exc: QuotaError
) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content=exc.body,
        headers=exc.headers,
    )


@dataclass(frozen=True)
class ResolvedLimit:
    """Limite efetivo: ``unlimited``, bloqueado ou numérico."""

    limit: int
    unlimited: bool
    blocked: bool


def _count_resource(db: Session, tenant_id, resource: str) -> int:
    if resource == QUOTA_APPLICATIONS:
        query = (
            select(func.count())
            .select_from(Application)
            .where(Application.tenant_id == tenant_id)
        )
    elif resource == QUOTA_DEVICES:
        query = (
            select(func.count())
            .select_from(Device)
            .join(Application, Device.app_id == Application.id)
            .where(Application.tenant_id == tenant_id)
        )
    elif resource == QUOTA_CONTAINERS:
        query = (
            select(func.count())
            .select_from(ApplicationInstance)
            .join(
                Application,
                ApplicationInstance.app_id == Application.id,
            )
            .where(Application.tenant_id == tenant_id)
        )
    elif resource == QUOTA_GATEWAYS:
        # Não há modelo local de gateway; a contagem real vive no
        # ChirpStack (documentado no design da issue). Até existir fluxo de
        # criação/consulta de gateway no control_api, o contador local é 0.
        return 0
    else:
        raise ValueError(f"unsupported quota resource: {resource}")
    return int(db.scalar(query) or 0)


def count_resource(db: Session, tenant_id, resource: str) -> int:
    """Contagem pública do recurso (usada em testes/documentação)."""
    return _count_resource(db, tenant_id, resource)


def _quota_row(db: Session, tenant_id, resource: str) -> TenantQuota | None:
    return db.scalars(
        select(TenantQuota).where(
            TenantQuota.tenant_id == tenant_id,
            TenantQuota.resource == resource,
        )
    ).one_or_none()


def resolve_limit(db: Session, tenant: Tenant, resource: str) -> ResolvedLimit:
    """Resolve o limite efetivo respeitando a precedência única."""
    if resource not in COUNTED_RESOURCES:
        raise ValueError(f"unsupported quota resource: {resource}")

    if resource == QUOTA_GATEWAYS and not tenant.can_have_gateways:
        return ResolvedLimit(limit=0, unlimited=False, blocked=True)

    row = _quota_row(db, tenant.id, resource)
    if row is not None:
        if row.limit == 0:
            return ResolvedLimit(limit=0, unlimited=False, blocked=True)
        return ResolvedLimit(
            limit=int(row.limit), unlimited=False, blocked=False
        )

    if resource == QUOTA_DEVICES:
        legacy = int(tenant.max_device_count or 0)
        return ResolvedLimit(
            limit=legacy,
            unlimited=legacy == 0,
            blocked=False,
        )
    if resource == QUOTA_GATEWAYS:
        legacy = int(tenant.max_gateway_count or 0)
        return ResolvedLimit(
            limit=legacy,
            unlimited=legacy == 0,
            blocked=False,
        )

    return ResolvedLimit(limit=0, unlimited=True, blocked=False)


def _lock_tenant(db: Session, tenant_id) -> Tenant:
    tenant = db.scalars(
        select(Tenant).where(Tenant.id == tenant_id).with_for_update()
    ).one_or_none()
    if tenant is None:
        raise LookupError(f"tenant not found: {tenant_id}")
    return tenant


def _check_one(
    db: Session,
    tenant: Tenant,
    resource: str,
    *,
    delta: int = 1,
) -> None:
    resolved = resolve_limit(db, tenant, resource)
    current = _count_resource(db, tenant.id, resource)
    if resolved.blocked:
        raise QuotaError(
            status_code=403,
            code="feature_disabled",
            resource=resource,
            limit=0,
            current=current,
        )
    if resolved.unlimited:
        return
    if current + delta > resolved.limit:
        raise QuotaError(
            status_code=429,
            code="quota_exceeded",
            resource=resource,
            limit=resolved.limit,
            current=current,
        )


def enforce_tenant_quotas(
    db: Session,
    tenant_id,
    resources: Iterable[str],
) -> None:
    """Bloqueia o tenant e valida uma ou mais quotas na mesma transação.

    O lock permanece até o commit/rollback do chamador; a inserção da linha
    contabilizada deve ocorrer na mesma transação, depois desta chamada.
    """
    tenant = _lock_tenant(db, tenant_id)
    for resource in resources:
        _check_one(db, tenant, resource)


def enforce_tenant_quota(
    db: Session,
    tenant_id,
    resource: str,
    *,
    delta: int = 1,
) -> None:
    """Atalho para um único recurso, com a mesma trava do tenant."""
    tenant = _lock_tenant(db, tenant_id)
    _check_one(db, tenant, resource, delta=delta)
