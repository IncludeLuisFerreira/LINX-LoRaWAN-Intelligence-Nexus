"""Autorização por tenant para os JWT de usuário.

O token de serviço interno (``principal is None``) representa uma chamada
entre serviços e continua com bypass: quem chama já validou o recurso. Para
JWT de usuário, o admin global acessa qualquer tenant e os demais precisam de
um vínculo em ``tenant_user``.
"""

from fastapi import HTTPException, status
from linx_shared.models.tenant_user import TenantUser
from linx_shared.models.user import User
from sqlalchemy.orm import Session

TENANT_ACCESS_DENIED = "Tenant access denied"
TENANT_ADMIN_REQUIRED = "Tenant admin privileges required"


def has_tenant_membership(
    db: Session, user_id, tenant_id
) -> TenantUser | None:
    """Devolve o vínculo do usuário com o tenant ou ``None``."""
    return db.get(TenantUser, (tenant_id, user_id))


def ensure_tenant_access(
    db: Session,
    principal: User | None,
    tenant_id,
    *,
    write: bool = False,
    device_write: bool = False,
) -> TenantUser | None:
    """Garante que o principal pode acessar o tenant.

    - ``principal is None``: token de serviço interno, sempre permitido.
    - ``principal.is_admin``: admin global, sempre permitido.
    - sem vínculo: 403 ``Tenant access denied``.
    - ``write=True`` exige vínculo com ``is_admin=True``; leitura basta ser
      membro. A distinção evita que um membro comum altere/apague o tenant.
    - ``device_write=True`` também aceita ``is_device_admin=True`` para
      operações de device (create/update/delete), alinhando a autorização ao
      claim ``device:<tenant_id>:create``.
    """
    if principal is None:
        return None
    if principal.is_admin:
        return None

    membership = has_tenant_membership(db, principal.id, tenant_id)
    if membership is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=TENANT_ACCESS_DENIED,
        )
    if write and not membership.is_admin:
        if device_write and membership.is_device_admin:
            return membership
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=TENANT_ADMIN_REQUIRED,
        )
    return membership
