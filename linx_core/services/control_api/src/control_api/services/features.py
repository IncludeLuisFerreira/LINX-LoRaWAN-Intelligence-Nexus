"""Feature gates por modalidade do tenant (#458).

Features exclusivas do console SaaS respondem ``403 feature_disabled`` para
tenants ``infra``. O bloqueio é explícito e não depende de semear zeros em
``tenant_quota``, preservando API/webhooks/SSE e ingestão que o modo
Infra/headless precisa consumir.
"""

from __future__ import annotations

from fastapi import Request
from fastapi.responses import JSONResponse
from linx_shared.models.tenant import Tenant
from linx_shared.plan_catalog import feature_enabled, resolve_modality
from sqlalchemy.orm import Session


class FeatureDisabledError(Exception):
    """Feature SaaS desabilitada para a modalidade do tenant."""

    def __init__(self, feature: str, modality: str) -> None:
        self.feature = feature
        self.modality = modality
        self.status_code = 403
        self.body = {
            "code": "feature_disabled",
            "feature": feature,
            "modality": modality,
        }
        super().__init__(f"feature_disabled: {feature} ({modality})")


def feature_disabled_exception_handler(
    _request: Request, exc: FeatureDisabledError
) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content=exc.body)


def require_tenant_feature(tenant: Tenant | None, feature: str) -> None:
    """Levanta ``FeatureDisabledError`` se a modalidade bloqueia feature."""
    if tenant is None:
        return
    modality = resolve_modality(tenant)
    if not feature_enabled(modality, feature):
        raise FeatureDisabledError(feature, modality)


def require_feature_for_tenant_id(
    db: Session, tenant_id, feature: str
) -> Tenant | None:
    tenant = db.get(Tenant, tenant_id)
    require_tenant_feature(tenant, feature)
    return tenant
