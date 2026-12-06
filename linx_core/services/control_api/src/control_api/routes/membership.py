"""Gerenciamento administrativo de vínculos usuário/tenant.

Endpoints montados com ``require_admin`` no ``main``: só admin global ou
token de serviço interno pode criar/remover memberships. É o caminho para
provisionar um usuário membro e demonstrar o isolamento por tenant.
"""

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, status
from linx_shared.core.uuid4 import UUID4
from linx_shared.db.base import get_db
from linx_shared.models.tenant import Tenant
from linx_shared.models.tenant_user import TenantUser
from linx_shared.models.user import User
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session

router = APIRouter(prefix="/api/v1/tenant", tags=["Tenant Members"])


class TenantMemberUpsert(BaseModel):
    user_id: UUID4
    is_admin: bool = False
    is_device_admin: bool = False
    is_gateway_admin: bool = False


class TenantMemberResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    tenant_id: UUID4
    user_id: UUID4
    is_admin: bool
    is_device_admin: bool
    is_gateway_admin: bool
    created_at: datetime
    updated_at: datetime


def _tenant_or_404(db: Session, tenant_id: UUID4) -> Tenant:
    tenant = db.get(Tenant, tenant_id)
    if tenant is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tenant not found!",
        )
    return tenant


@router.post(
    "/{tenant_id}/members",
    status_code=status.HTTP_201_CREATED,
    response_model=TenantMemberResponse,
)
def upsert_tenant_member(
    tenant_id: UUID4,
    payload: TenantMemberUpsert,
    db: Session = Depends(get_db),
):
    _tenant_or_404(db, tenant_id)
    user = db.get(User, payload.user_id)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found!",
        )

    membership = db.get(TenantUser, (tenant_id, payload.user_id))
    if membership is None:
        membership = TenantUser(
            tenant_id=tenant_id,
            user_id=payload.user_id,
            is_admin=payload.is_admin,
            is_device_admin=payload.is_device_admin,
            is_gateway_admin=payload.is_gateway_admin,
        )
        db.add(membership)
    else:
        membership.is_admin = payload.is_admin
        membership.is_device_admin = payload.is_device_admin
        membership.is_gateway_admin = payload.is_gateway_admin

    db.commit()
    db.refresh(membership)
    return membership


@router.get(
    "/{tenant_id}/members",
    status_code=status.HTTP_200_OK,
    response_model=list[TenantMemberResponse],
)
def list_tenant_members(
    tenant_id: UUID4,
    db: Session = Depends(get_db),
):
    _tenant_or_404(db, tenant_id)
    return db.scalars(
        select(TenantUser)
        .where(TenantUser.tenant_id == tenant_id)
        .order_by(TenantUser.created_at, TenantUser.user_id)
    ).all()


@router.delete(
    "/{tenant_id}/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT
)
def delete_tenant_member(
    tenant_id: UUID4,
    user_id: UUID4,
    db: Session = Depends(get_db),
):
    _tenant_or_404(db, tenant_id)
    membership = db.get(TenantUser, (tenant_id, user_id))
    if membership is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Membership not found!",
        )
    db.delete(membership)
    db.commit()
    return None
