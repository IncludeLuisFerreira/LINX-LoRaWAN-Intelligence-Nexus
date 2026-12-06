import logging
from typing import Any
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Request,
    Response,
    status,
)
from linx_shared.core.exceptions import ExternalServiceError
from linx_shared.core.uuid4 import UUID4, ensure_uuid_v4
from linx_shared.db.base import get_db
from linx_shared.models.tenant import Tenant
from linx_shared.models.tenant_user import TenantUser
from linx_shared.models.user import User
from linx_shared.schemas.tenant import (
    TenantCreate,
    TenantResponse,
    TenantUpdate,
)
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from control_api.auth import AUTH_HEADERS, get_current_principal
from control_api.authorization import ensure_tenant_access
from control_api.chirpstack import ChirpStackClient
from control_api.dependencies import get_chirpstack_client

router = APIRouter(prefix="/api/v1/tenant", tags=["Tenant"])

logger = logging.getLogger(__name__)


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers=AUTH_HEADERS,
    )


def _subject_id(principal: dict[str, Any] | None) -> UUID | None:
    """Extrai o ``sub`` do JWT; ``None`` para token de serviço."""
    if principal is None:
        return None
    raw_sub = principal.get("sub")
    try:
        return UUID(str(raw_sub))
    except (TypeError, ValueError) as exc:
        raise _unauthorized() from exc


def _delete_tenant_best_effort(
    chirpstack: ChirpStackClient, tenant_id: str
) -> None:
    try:
        chirpstack.delete_tenant(tenant_id)
    except ExternalServiceError:
        logger.warning(
            "Failed to delete tenant %s in ChirpStack; continuing", tenant_id
        )


def get_tenant_or_404(
    tenant_id: UUID4,
    db: Session = Depends(get_db),
    principal: dict[str, Any] | None = Depends(get_current_principal),
) -> Tenant:
    """Busca um tenant e valida o acesso de leitura do principal."""
    tenant = db.get(Tenant, tenant_id)
    if not tenant:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Tenant not found!"
        )
    ensure_tenant_access(principal, tenant.id)
    return tenant


@router.post(
    "/", status_code=status.HTTP_201_CREATED, response_model=TenantResponse
)
def create_tenant(
    payload: TenantCreate,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    chirpstack: ChirpStackClient = Depends(get_chirpstack_client),
    principal: dict[str, Any] | None = Depends(get_current_principal),
):
    # Valida o ``sub`` antes de criar no ChirpStack para não deixar tenant
    # órfão no serviço externo se o token for inválido.
    user_id = _subject_id(principal) if principal is not None else None

    try:
        chirpstack_tenant_id = chirpstack.create_tenant(
            payload.name, payload.description
        )
    except ExternalServiceError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to create tenant in ChirpStack: {exc.message}",
        ) from exc

    try:
        tenant_uuid = ensure_uuid_v4(chirpstack_tenant_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=(
                "ChirpStack returned invalid tenant ID: "
                f"{chirpstack_tenant_id}"
            ),
        )

    new_tenant = Tenant(
        id=tenant_uuid,
        name=payload.name,
        description=payload.description,
    )
    db.add(new_tenant)
    if principal is not None:
        # Quem cria o tenant via JWT passa a ser admin dele na mesma
        # transação; chamadas com token de serviço não têm usuário associado.
        if user_id is not None and db.get(User, user_id) is not None:
            db.add(
                TenantUser(
                    tenant_id=new_tenant.id,
                    user_id=user_id,
                    is_admin=True,
                )
            )
    try:
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        _delete_tenant_best_effort(chirpstack, chirpstack_tenant_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to persist tenant!",
        ) from None
    db.refresh(new_tenant)

    response.headers["Location"] = str(
        request.url_for("get_tenant", tenant_id=new_tenant.id)
    )
    return new_tenant


@router.get(
    "", status_code=status.HTTP_200_OK, response_model=list[TenantResponse]
)
def list_tenants(
    skip: int = 0,
    limit: int = 100,
    db: Session = Depends(get_db),
    principal: dict[str, Any] | None = Depends(get_current_principal),
):
    query = select(Tenant).order_by(Tenant.created_at, Tenant.id)
    if principal is not None and principal.get("is_admin") is not True:
        # Não-admin só enxerga tenants em que possui vínculo; admin global e
        # token de serviço continuam vendo todos.
        user_id = _subject_id(principal)
        query = query.join(
            TenantUser, TenantUser.tenant_id == Tenant.id
        ).where(TenantUser.user_id == user_id)
    tenants = db.scalars(query.offset(skip).limit(limit)).all()
    return tenants


@router.get(
    "/{tenant_id}",
    status_code=status.HTTP_200_OK,
    response_model=TenantResponse,
)
def get_tenant(tenant: Tenant = Depends(get_tenant_or_404)):
    return tenant


@router.patch(
    "/{tenant_id}",
    status_code=status.HTTP_200_OK,
    response_model=TenantResponse,
)
def update_tenant(
    payload: TenantUpdate,
    tenant: Tenant = Depends(get_tenant_or_404),
    db: Session = Depends(get_db),
    chirpstack: ChirpStackClient = Depends(get_chirpstack_client),
    principal: dict[str, Any] | None = Depends(get_current_principal),
):
    ensure_tenant_access(principal, tenant.id, write=True)
    update_data = payload.model_dump(exclude_unset=True)
    name = update_data.get("name", tenant.name)
    description = update_data.get("description", tenant.description)

    for key, value in update_data.items():
        setattr(tenant, key, value)
    db.commit()
    db.refresh(tenant)

    try:
        chirpstack.update_tenant(str(tenant.id), name, description)
    except ExternalServiceError:
        logger.warning(
            "ChirpStack update failed for tenant %s; DB already updated",
            tenant.id,
        )

    return tenant


@router.delete("/{tenant_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_tenant(
    tenant: Tenant = Depends(get_tenant_or_404),
    db: Session = Depends(get_db),
    chirpstack: ChirpStackClient = Depends(get_chirpstack_client),
    principal: dict[str, Any] | None = Depends(get_current_principal),
):
    ensure_tenant_access(principal, tenant.id, write=True)
    try:
        chirpstack.delete_tenant(str(tenant.id))
    except ExternalServiceError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to delete tenant in ChirpStack: {exc.message}",
        ) from exc

    db.delete(tenant)
    db.commit()
    return None
