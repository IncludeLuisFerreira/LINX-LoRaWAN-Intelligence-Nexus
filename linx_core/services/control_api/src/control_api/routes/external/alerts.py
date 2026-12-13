"""Rotas externas de alertas (#375)."""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Query, status
from linx_shared.core.uuid4 import UUID4
from linx_shared.db.base import get_db
from linx_shared.models.api_credential import ApiCredential
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session

from control_api.auth import require_external_scope
from control_api.models import Alert, Rule
from control_api.routes.external.apps import ensure_app
from control_api.routes.external.audit import audit_external_request

router = APIRouter(tags=["External"])


class ExternalAlertResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID4
    rule_id: UUID4
    dev_eui: str
    triggered_at: datetime
    message: str
    notified: bool


@router.get(
    "/apps/{app_id}/alerts",
    status_code=status.HTTP_200_OK,
    response_model=list[ExternalAlertResponse],
)
def list_app_alerts(
    app_id: UUID4,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=100),
    db: Session = Depends(get_db),
    credential: ApiCredential = Depends(require_external_scope("alerts:read")),
    _audit: None = Depends(audit_external_request),
) -> list[Alert]:
    ensure_app(credential, app_id)
    # Alert não guarda application_id: o vínculo vem pela Rule.
    return list(
        db.scalars(
            select(Alert)
            .join(Rule, Alert.rule_id == Rule.id)
            .where(Rule.application_id == app_id)
            .order_by(Alert.triggered_at.desc(), Alert.id)
            .offset(skip)
            .limit(limit)
        ).all()
    )
