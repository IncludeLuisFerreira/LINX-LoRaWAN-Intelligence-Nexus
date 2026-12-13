"""Rotas externas de aplicação (#375)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from linx_shared.core.uuid4 import UUID4
from linx_shared.db.base import get_db
from linx_shared.models.api_credential import ApiCredential
from linx_shared.models.application import Application
from linx_shared.schemas.application import ApplicationResponse
from sqlalchemy.orm import Session

from control_api.auth import require_external_scope
from control_api.routes.external.audit import audit_external_request

router = APIRouter(tags=["External"])


def ensure_app(credential: ApiCredential, app_id: uuid.UUID) -> None:
    """O app do path precisa ser o da chave; divergência nunca vaza."""

    if credential.application_id != app_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Application not found!",
        )


def load_app(db: Session, app_id: uuid.UUID) -> Application:
    application = db.get(Application, app_id)
    if application is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Application not found!",
        )
    return application


@router.get(
    "/apps/{app_id}",
    status_code=status.HTTP_200_OK,
    response_model=ApplicationResponse,
)
def get_app(
    app_id: UUID4,
    db: Session = Depends(get_db),
    credential: ApiCredential = Depends(require_external_scope("apps:read")),
    _audit: None = Depends(audit_external_request),
) -> Application:
    ensure_app(credential, app_id)
    return load_app(db, app_id)
