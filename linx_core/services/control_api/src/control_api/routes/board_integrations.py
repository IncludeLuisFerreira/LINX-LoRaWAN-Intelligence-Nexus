"""CRUD JWT de integrações de saída para boards IoT (#TBD).

Uma integração pertence a uma aplicação; o ``kind`` é validado no schema (e
no registry de adapters do telemetry-edge) para que um novo board não exija
migration. O token nunca é devolvido: a resposta expõe apenas
``has_credentials`` e os ``dev_eui`` mapeados.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from linx_shared.core.uuid4 import UUID4
from linx_shared.db.base import get_db
from linx_shared.models.application import Application
from linx_shared.models.board_delivery import BoardDelivery
from linx_shared.models.board_integration import BoardIntegration
from linx_shared.models.tenant import Tenant
from linx_shared.security.secrets import (
    decrypt_secret,
    encrypt_secret,
    load_secret_encryption_key,
)
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from control_api.auth import require_access_token
from control_api.authorization import ensure_tenant_access
from control_api.config import settings

router = APIRouter(prefix="/api/v1/tenant", tags=["Board Integration"])

BoardKind = Literal["thingsboard"]


class BoardCredentials(BaseModel):
    model_config = ConfigDict(extra="forbid")

    device_tokens: dict[str, str] = Field(default_factory=dict)


class BoardIntegrationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: BoardKind
    config: dict[str, Any] = Field(default_factory=dict)
    credentials: BoardCredentials | None = None
    enabled: bool = True


class BoardIntegrationUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    config: dict[str, Any] | None = None
    credentials: BoardCredentials | None = None
    remove_device_euis: list[str] | None = None
    enabled: bool | None = None


class BoardIntegrationResponse(BaseModel):
    id: UUID4
    application_id: UUID4
    kind: str
    enabled: bool
    config: dict[str, Any]
    has_credentials: bool
    device_euis: list[str]
    created_at: datetime
    updated_at: datetime


class BoardDeliveryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    integration_id: UUID4
    application_id: UUID4
    event_id: uuid.UUID
    event_type: str
    status: str
    attempts: int
    last_status_code: int | None
    last_error: str | None
    next_attempt_at: datetime | None
    created_at: datetime
    completed_at: datetime | None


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


def _encrypt_credentials(credentials: BoardCredentials | None) -> bytes | None:
    if credentials is None or not credentials.device_tokens:
        return None
    key = load_secret_encryption_key(settings.linx_encryption_key)
    payload = json.dumps(credentials.model_dump())
    return encrypt_secret(payload, key).encode("utf-8")


def _decrypt_credentials(integration: BoardIntegration) -> dict[str, str]:
    blob = integration.credentials_encrypted
    if not blob:
        return {}
    try:
        key = load_secret_encryption_key(settings.linx_encryption_key)
        raw = decrypt_secret(blob.decode("utf-8"), key)
        data = json.loads(raw)
        tokens = data.get("device_tokens") or {}
        return {str(k): str(v) for k, v in tokens.items()}
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
        return {}


def _to_response(integration: BoardIntegration) -> BoardIntegrationResponse:
    tokens = _decrypt_credentials(integration)
    return BoardIntegrationResponse(
        id=integration.id,
        application_id=integration.application_id,
        kind=integration.kind,
        enabled=integration.enabled,
        config=integration.config or {},
        has_credentials=bool(integration.credentials_encrypted),
        device_euis=sorted(tokens),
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
        config=payload.config,
        credentials_encrypted=_encrypt_credentials(payload.credentials),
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
    if data.get("config") is not None:
        integration.config = data["config"]
    if data.get("enabled") is not None:
        integration.enabled = data["enabled"]
    if data.get("credentials") is not None or data.get("remove_device_euis"):
        tokens = _decrypt_credentials(integration)
        credentials = data.get("credentials") or {}
        tokens.update(credentials.get("device_tokens") or {})
        for eui in data.get("remove_device_euis") or []:
            tokens.pop(str(eui), None)
        integration.credentials_encrypted = _encrypt_credentials(
            BoardCredentials(device_tokens=tokens)
        )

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


@router.get(
    "/{tenant_id}/applications/{app_id}/board-integrations/"
    "{integration_id}/deliveries",
    status_code=status.HTTP_200_OK,
    response_model=list[BoardDeliveryResponse],
)
def list_board_deliveries(
    tenant_id: UUID4,
    app_id: UUID4,
    integration_id: UUID4,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=100),
    db: Session = Depends(get_db),
    principal: dict[str, Any] = Depends(require_access_token),
):
    _require_tenant(db, tenant_id)
    ensure_tenant_access(principal, tenant_id)
    _require_application(db, tenant_id, app_id)
    _load_integration(db, app_id, integration_id)

    return db.scalars(
        select(BoardDelivery)
        .where(
            BoardDelivery.integration_id == integration_id,
            BoardDelivery.application_id == app_id,
        )
        .order_by(BoardDelivery.created_at.desc(), BoardDelivery.id)
        .offset(skip)
        .limit(limit)
    ).all()
