"""Rotas JWT de gestão das credenciais de API externa (#367).

A chave completa só é devolvida na criação e na rotação. A listagem expõe
apenas metadados mascarados (prefixo), nunca ``key`` ou ``key_hash``.
"""

import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from linx_shared.core.uuid4 import UUID4
from linx_shared.db.base import get_db
from linx_shared.models.api_credential import ApiCredential
from linx_shared.models.application import Application
from linx_shared.models.tenant import Tenant
from linx_shared.models.user import User
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.orm import Session

from control_api.auth import require_access_token
from control_api.authorization import ensure_tenant_access
from control_api.services.api_credential_service import (
    ApiCredentialError,
    ApiCredentialService,
)
from control_api.services.audit_service import (
    actor_from_principal,
    record_audit,
)

router = APIRouter(prefix="/api/v1/tenant", tags=["ApiCredential"])


class ApiCredentialCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=100)
    scopes: list[str]
    expires_at: datetime | None = None

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("name must not be blank")
        return cleaned


class ApiCredentialResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID4
    name: str
    key_prefix: str
    scopes: list[str]
    expires_at: datetime | None
    revoked_at: datetime | None
    last_used_at: datetime | None
    created_at: datetime


class ApiCredentialWithKeyResponse(ApiCredentialResponse):
    key: str


def get_api_credential_service() -> ApiCredentialService:
    return ApiCredentialService()


def _created_by(db: Session, principal: dict[str, Any]) -> uuid.UUID | None:
    """Resolve ``created_by`` só quando o ``sub`` existe na tabela de usuários.

    O JWT pode vir de um usuário ainda não sincronizado localmente; nesse caso
    gravamos ``NULL`` em vez de violar a FK.
    """
    raw = principal.get("sub")
    try:
        candidate = uuid.UUID(str(raw))
    except (TypeError, ValueError):
        return None
    if db.get(User, candidate) is None:
        return None
    return candidate


def _require_tenant(db: Session, tenant_id: uuid.UUID) -> None:
    if db.get(Tenant, tenant_id) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tenant not found!",
        )


def _require_application(
    db: Session, tenant_id: uuid.UUID, app_id: uuid.UUID
) -> Application:
    application = db.get(Application, app_id)
    if not application or application.tenant_id != tenant_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Application not found!",
        )
    return application


def _require_application_credential(
    db: Session, app_id: uuid.UUID, credential_id: uuid.UUID
) -> ApiCredential:
    credential = db.get(ApiCredential, credential_id)
    if credential is None or credential.application_id != app_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Credential not found!",
        )
    return credential


def _raised(exc: ApiCredentialError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=str(exc))


def _with_key(
    credential: ApiCredential, full_key: str
) -> ApiCredentialWithKeyResponse:
    masked = ApiCredentialResponse.model_validate(credential).model_dump()
    return ApiCredentialWithKeyResponse(**masked, key=full_key)


@router.post(
    "/{tenant_id}/applications/{app_id}/api-keys",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiCredentialWithKeyResponse,
)
def create_credential(
    tenant_id: UUID4,
    app_id: UUID4,
    payload: ApiCredentialCreate,
    db: Session = Depends(get_db),
    principal: dict[str, Any] = Depends(require_access_token),
    service: ApiCredentialService = Depends(get_api_credential_service),
):
    _require_tenant(db, tenant_id)
    ensure_tenant_access(principal, tenant_id, write=True)
    _require_application(db, tenant_id, app_id)

    try:
        credential, full_key = service.create(
            db,
            application_id=app_id,
            name=payload.name,
            scopes=payload.scopes,
            expires_at=payload.expires_at,
            created_by=_created_by(db, principal),
        )
    except ApiCredentialError as exc:
        raise _raised(exc) from exc

    record_audit(
        tenant_id=tenant_id,
        actor=actor_from_principal(principal),
        action="create",
        resource_type="api_credential",
        resource_id=credential.id,
        delta={
            "app_id": str(app_id),
            "name": credential.name,
            "scopes": list(credential.scopes or []),
        },
    )
    return _with_key(credential, full_key)


@router.get(
    "/{tenant_id}/applications/{app_id}/api-keys",
    status_code=status.HTTP_200_OK,
    response_model=list[ApiCredentialResponse],
)
def list_credentials(
    tenant_id: UUID4,
    app_id: UUID4,
    db: Session = Depends(get_db),
    principal: dict[str, Any] = Depends(require_access_token),
    service: ApiCredentialService = Depends(get_api_credential_service),
):
    _require_tenant(db, tenant_id)
    ensure_tenant_access(principal, tenant_id)
    _require_application(db, tenant_id, app_id)

    return service.list(db, app_id)


@router.post(
    "/{tenant_id}/applications/{app_id}/api-keys/{credential_id}/rotate",
    status_code=status.HTTP_200_OK,
    response_model=ApiCredentialWithKeyResponse,
)
def rotate_credential(
    tenant_id: UUID4,
    app_id: UUID4,
    credential_id: UUID4,
    db: Session = Depends(get_db),
    principal: dict[str, Any] = Depends(require_access_token),
    service: ApiCredentialService = Depends(get_api_credential_service),
):
    _require_tenant(db, tenant_id)
    ensure_tenant_access(principal, tenant_id, write=True)
    _require_application(db, tenant_id, app_id)
    _require_application_credential(db, app_id, credential_id)

    try:
        credential, full_key = service.rotate(db, credential_id)
    except ApiCredentialError as exc:
        raise _raised(exc) from exc

    record_audit(
        tenant_id=tenant_id,
        actor=actor_from_principal(principal),
        action="rotate",
        resource_type="api_credential",
        resource_id=credential.id,
        delta={
            "app_id": str(app_id),
            "rotated_from": str(credential_id),
            "name": credential.name,
        },
    )
    return _with_key(credential, full_key)


@router.delete(
    "/{tenant_id}/applications/{app_id}/api-keys/{credential_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def revoke_credential(
    tenant_id: UUID4,
    app_id: UUID4,
    credential_id: UUID4,
    db: Session = Depends(get_db),
    principal: dict[str, Any] = Depends(require_access_token),
    service: ApiCredentialService = Depends(get_api_credential_service),
):
    _require_tenant(db, tenant_id)
    ensure_tenant_access(principal, tenant_id, write=True)
    _require_application(db, tenant_id, app_id)
    _require_application_credential(db, app_id, credential_id)

    try:
        service.revoke(db, credential_id)
    except ApiCredentialError as exc:
        raise _raised(exc) from exc

    record_audit(
        tenant_id=tenant_id,
        actor=actor_from_principal(principal),
        action="revoke",
        resource_type="api_credential",
        resource_id=credential_id,
        delta={"app_id": str(app_id)},
    )
    return None
