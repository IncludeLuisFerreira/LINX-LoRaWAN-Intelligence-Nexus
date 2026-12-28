"""Autorização por tenant baseada nas claims do access JWT.

O control_api não consulta as tabelas de identidade. O `identity_api` já
emitiu o token com `is_admin` e `permissions`; aqui só validamos o escopo do
tenant. Token de serviço interno (``principal is None``) tem bypass, pois o
chamador já validou o recurso.

A revogação usa versões no Redis compartilhado (#446): ``ver`` global do
usuário (desativação/remoção/papel global) e ``tenant_ver`` por vínculo
(remoção/rebaixamento de membership). A checagem é fail-closed por padrão;
ver ADR 0002 (emenda) e ADR 0004.
"""

from typing import Any

from fastapi import Depends, HTTPException, status

from control_api.auth import get_current_principal
from control_api.revocation import validate_tenant_version

TENANT_ACCESS_DENIED = "Tenant access denied"
TENANT_ADMIN_REQUIRED = "Tenant admin privileges required"


def _permissions(principal: dict[str, Any]) -> set[str]:
    raw = principal.get("permissions")
    if not isinstance(raw, list):
        return set()
    return {item for item in raw if isinstance(item, str)}


def require_permission(permission: str):
    """Dependency factory que exige uma claim literal de permissão.

    Token de serviço (``principal is None``) e admin global têm bypass, pois
    a chamada interna já validou o recurso. Demais principals precisam da
    permissão exata no claim ``permissions``.
    """

    def dependency(
        principal: dict[str, Any] | None = Depends(get_current_principal),
    ) -> dict[str, Any] | None:
        if principal is None or principal.get("is_admin") is True:
            return principal
        if permission not in _permissions(principal):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Missing permission: {permission}",
            )
        return principal

    return dependency


def ensure_tenant_access(
    principal: dict[str, Any] | None,
    tenant_id,
    *,
    write: bool = False,
    device_write: bool = False,
) -> None:
    """Garante que o principal pode acessar o tenant.

    - ``principal is None``: token de serviço interno, permitido.
    - ``is_admin`` no JWT: admin global, permitido.
    - leitura: exige ``tenant:<id>:read`` ou ``tenant:<id>:admin``.
    - escrita: exige ``tenant:<id>:admin``; ``device_write`` também aceita
      ``device:<id>:create``.
    """
    if principal is None:
        return
    if principal.get("is_admin") is True:
        return

    permissions = _permissions(principal)
    tenant_key = str(tenant_id)
    tenant_ver = principal.get("tenant_ver")
    has_tenant_snapshot = isinstance(tenant_ver, dict) and (
        tenant_key in tenant_ver
    )
    has_tenant_claim = any(
        permission.startswith(
            (f"tenant:{tenant_key}:", f"device:{tenant_key}:")
        )
        for permission in permissions
    )
    if has_tenant_snapshot or has_tenant_claim:
        validate_tenant_version(principal, tenant_id)
    tenant_admin = f"tenant:{tenant_key}:admin"
    tenant_read = f"tenant:{tenant_key}:read"

    if write:
        if tenant_admin in permissions:
            return
        if device_write and f"device:{tenant_key}:create" in permissions:
            return
        if tenant_read not in permissions:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=TENANT_ACCESS_DENIED,
            )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=TENANT_ADMIN_REQUIRED,
        )

    if tenant_read in permissions or tenant_admin in permissions:
        return
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail=TENANT_ACCESS_DENIED,
    )
