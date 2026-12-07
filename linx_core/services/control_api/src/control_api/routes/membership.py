"""Gerenciamento de vínculos usuário/tenant.

O admin do tenant pode gerenciar apenas o próprio tenant. Admin global e token
de serviço interno mantêm bypass. A remoção/rebaixamento do último admin do
tenant é bloqueada para não deixar o tenant sem administrador.
"""

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from linx_shared.core.uuid4 import UUID4
from linx_shared.db.base import get_db
from linx_shared.models.tenant import Tenant
from linx_shared.models.tenant_user import TenantUser
from linx_shared.models.user import User
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from control_api.auth import get_current_principal
from control_api.authorization import ensure_tenant_access

router = APIRouter(prefix="/api/v1/tenant", tags=["Tenant Members"])

LAST_ADMIN_ERROR = "Tenant must keep at least one admin"


class TenantMemberUpsert(BaseModel):
    user_id: UUID4
    is_admin: bool = False
    is_device_admin: bool = False
    is_gateway_admin: bool = False


class TenantMemberResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    tenant_id: UUID4
    user_id: UUID4
    email: str
    is_admin: bool
    is_active: bool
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


def _other_admins_count(
    db: Session, tenant_id: UUID4, exclude_user_id: UUID4
) -> int:
    return int(
        db.scalar(
            select(func.count())
            .select_from(TenantUser)
            .where(
                TenantUser.tenant_id == tenant_id,
                TenantUser.is_admin.is_(True),
                TenantUser.user_id != exclude_user_id,
            )
        )
        or 0
    )


def _member_response(
    membership: TenantUser, user: User
) -> TenantMemberResponse:
    return TenantMemberResponse(
        tenant_id=membership.tenant_id,
        user_id=membership.user_id,
        email=user.email,
        is_admin=membership.is_admin,
        is_active=user.is_active,
        is_device_admin=membership.is_device_admin,
        is_gateway_admin=membership.is_gateway_admin,
        created_at=membership.created_at,
        updated_at=membership.updated_at,
    )


@router.post(
    "/{tenant_id}/members",
    status_code=status.HTTP_201_CREATED,
    response_model=TenantMemberResponse,
)
def upsert_tenant_member(
    tenant_id: UUID4,
    payload: TenantMemberUpsert,
    db: Session = Depends(get_db),
    principal: dict[str, Any] | None = Depends(get_current_principal),
):
    _tenant_or_404(db, tenant_id)
    ensure_tenant_access(principal, tenant_id, write=True)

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
        if (
            membership.is_admin
            and not payload.is_admin
            and _other_admins_count(db, tenant_id, payload.user_id) == 0
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=LAST_ADMIN_ERROR,
            )
        membership.is_admin = payload.is_admin
        membership.is_device_admin = payload.is_device_admin
        membership.is_gateway_admin = payload.is_gateway_admin

    db.commit()
    db.refresh(membership)
    return _member_response(membership, user)


@router.get(
    "/{tenant_id}/members",
    status_code=status.HTTP_200_OK,
    response_model=list[TenantMemberResponse],
)
def list_tenant_members(
    tenant_id: UUID4,
    db: Session = Depends(get_db),
    principal: dict[str, Any] | None = Depends(get_current_principal),
):
    _tenant_or_404(db, tenant_id)
    ensure_tenant_access(principal, tenant_id)

    rows = db.execute(
        select(TenantUser, User)
        .join(User, User.id == TenantUser.user_id)
        .where(TenantUser.tenant_id == tenant_id)
        .order_by(TenantUser.created_at, TenantUser.user_id)
    ).all()
    return [_member_response(membership, user) for membership, user in rows]


@router.delete(
    "/{tenant_id}/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT
)
def delete_tenant_member(
    tenant_id: UUID4,
    user_id: UUID4,
    db: Session = Depends(get_db),
    principal: dict[str, Any] | None = Depends(get_current_principal),
):
    _tenant_or_404(db, tenant_id)
    ensure_tenant_access(principal, tenant_id, write=True)

    membership = db.get(TenantUser, (tenant_id, user_id))
    if membership is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Membership not found!",
        )
    if (
        membership.is_admin
        and _other_admins_count(db, tenant_id, user_id) == 0
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=LAST_ADMIN_ERROR,
        )
    db.delete(membership)
    db.commit()
    return None
