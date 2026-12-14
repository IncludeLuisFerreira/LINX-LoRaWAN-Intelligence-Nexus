"""CRUD JWT de integrações de board IoT (#TBD).

Uma integração pertence a uma aplicação e é identificada por ``kind``. Após a
remoção do fluxo outbound, a tabela ``board_integrations`` permanece como
shell da integração (habilitar/desabilitar/excluir) que será reaproveitado
pelo endpoint de leitura de telemetria.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from linx_shared.core.uuid4 import UUID4
from linx_shared.db.base import get_db
from linx_shared.models.application import Application
from linx_shared.models.board_integration import BoardIntegration
from linx_shared.models.tenant import Tenant
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from control_api.auth import require_access_token
from control_api.authorization import ensure_tenant_access

router = APIRouter(prefix="/api/v1/tenant", tags=["Board Integration"])

BoardKind = Literal["thingsboard"]


class BoardIntegrationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: BoardKind
    enabled: bool = True


class BoardIntegrationUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool | None = None


class BoardIntegrationResponse(BaseModel):
    id: UUID4
    application_id: UUID4
    kind: str
    enabled: bool
    config: dict[str, Any]
    created_at: datetime
    updated_at: datetime


def _not_found(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=detail)


def _require_tenant(db: Session, tenant_id: uuid.UUID) -> None:
    if db.get(Tenant, tenant_id) is None:
        raise _not_found("Tenant not found!")


def _require_application(
    db: Session, tenant_id: uuid.UUID, app_id: uuid.UUID
) -> Application:
    application = db.get(Application, app_id)
    if not application or application.tenant_id != tenant_id:
        raise _not_found("Application not found!")
    return application


def _to_response(integration: BoardIntegration) -> BoardIntegrationResponse:
    return BoardIntegrationResponse(
        id=integration.id,
        application_id=integration.application_id,
        kind=integration.kind,
        enabled=integration.enabled,
        config=integration.config or {},
        created_at=integration.created_at,
        updated_at=integration.updated_at,
    )


def _load_integration(
    db: Session, app_id: uuid.UUID, integration_id: uuid.UUID
) -> BoardIntegration:
    integration = db.scalar(
        select(BoardIntegration).where(
            BoardIntegration.id == integration_id,
            BoardIntegration.application_id == app_id,
        )
    )
    if integration is None:
        raise _not_found("Board integration not found!")
    return integration


@router.post(
    "/{tenant_id}/applications/{app_id}/board-integrations",
    status_code=status.HTTP_201_CREATED,
    response_model=BoardIntegrationResponse,
)
def create_board_integration(
    tenant_id: UUID4,
    app_id: UUID4,
    payload: BoardIntegrationCreate,
    db: Session = Depends(get_db),
    principal: dict[str, Any] = Depends(require_access_token),
) -> BoardIntegrationResponse:
    _require_tenant(db, tenant_id)
    ensure_tenant_access(principal, tenant_id, write=True)
    _require_application(db, tenant_id, app_id)

    existing = db.scalar(
        select(BoardIntegration).where(
            BoardIntegration.application_id == app_id,
            BoardIntegration.kind == payload.kind,
        )
    )
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Board integration already exists for this kind",
        )

    integration = BoardIntegration(
        application_id=app_id,
        kind=payload.kind,
        enabled=payload.enabled,
        config={},
        credentials_encrypted=None,
    )
    db.add(integration)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Board integration already exists for this kind",
        ) from exc
    db.refresh(integration)
    return _to_response(integration)


@router.get(
    "/{tenant_id}/applications/{app_id}/board-integrations",
    status_code=status.HTTP_200_OK,
    response_model=list[BoardIntegrationResponse],
)
def list_board_integrations(
    tenant_id: UUID4,
    app_id: UUID4,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=100),
    db: Session = Depends(get_db),
    principal: dict[str, Any] = Depends(require_access_token),
):
    _require_tenant(db, tenant_id)
    ensure_tenant_access(principal, tenant_id)
    _require_application(db, tenant_id, app_id)

    rows = db.scalars(
        select(BoardIntegration)
        .where(BoardIntegration.application_id == app_id)
        .order_by(BoardIntegration.created_at, BoardIntegration.id)
        .offset(skip)
        .limit(limit)
    ).all()
    return [_to_response(row) for row in rows]


@router.patch(
    "/{tenant_id}/applications/{app_id}/board-integrations/{integration_id}",
    status_code=status.HTTP_200_OK,
    response_model=BoardIntegrationResponse,
)
def update_board_integration(
    tenant_id: UUID4,
    app_id: UUID4,
    integration_id: UUID4,
    payload: BoardIntegrationUpdate,
    db: Session = Depends(get_db),
    principal: dict[str, Any] = Depends(require_access_token),
) -> BoardIntegrationResponse:
    _require_tenant(db, tenant_id)
    ensure_tenant_access(principal, tenant_id, write=True)
    _require_application(db, tenant_id, app_id)
    integration = _load_integration(db, app_id, integration_id)

    data = payload.model_dump(exclude_unset=True)
    if data.get("enabled") is not None:
        integration.enabled = data["enabled"]

    db.commit()
    db.refresh(integration)
    return _to_response(integration)


@router.delete(
    "/{tenant_id}/applications/{app_id}/board-integrations/{integration_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_board_integration(
    tenant_id: UUID4,
    app_id: UUID4,
    integration_id: UUID4,
    db: Session = Depends(get_db),
    principal: dict[str, Any] = Depends(require_access_token),
):
    _require_tenant(db, tenant_id)
    ensure_tenant_access(principal, tenant_id, write=True)
    _require_application(db, tenant_id, app_id)
    integration = _load_integration(db, app_id, integration_id)

    db.delete(integration)
    db.commit()
    return None
