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
from uuid import UUID

from fastapi import Depends, HTTPException, status
from linx_shared.db.base import get_db
from linx_shared.models.tenant_user import TenantUser
from sqlalchemy import select
from sqlalchemy.orm import Session

from control_api.auth import get_current_principal
from control_api.config import parse_gateway_ops_tenant_allowlist, settings
from control_api.redis_client import get_auth_redis
from control_api.revocation import validate_tenant_version

TENANT_ACCESS_DENIED = "Tenant access denied"
TENANT_ADMIN_REQUIRED = "Tenant admin privileges required"
GATEWAY_OPS_ACCESS_DENIED = "Gateway ops access denied"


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


def _token_tenant_ids(principal: dict[str, Any]) -> set[UUID]:
    """Extrai tenants inequívocos das claims de permissions/tenant_ver."""
    tenants: set[UUID] = set()
    permissions = _permissions(principal)
    for permission in permissions:
        parts = permission.split(":")
        if len(parts) < 3 or parts[0] not in {"tenant", "device"}:
            continue
        try:
            tenants.add(UUID(parts[1]))
        except ValueError:
            continue
    tenant_ver = principal.get("tenant_ver")
    if isinstance(tenant_ver, dict):
        for raw in tenant_ver:
            try:
                tenants.add(UUID(str(raw)))
            except ValueError:
                continue
    return tenants


def require_gateway_ops_access(
    principal: dict[str, Any] | None = Depends(get_current_principal),
    db: Session = Depends(get_db),
    redis: Any = Depends(get_auth_redis),
) -> dict[str, Any] | None:
    """Autoriza operações da frota de gateways compartilhados (#459).

    - X-Service-Token válido (``principal is None``) e admin global passam;
    - JWT não-admin exige ``TenantUser.is_gateway_admin`` num tenant da
      allowlist ops (CSV em ``GATEWAY_FLEET_TENANT_IDS``; vazia/malformada
      nunca libera: vazia é fail-closed, malformada falha no startup);
    - o tenant do vínculo precisa coincidir com o contexto do token
      (permissions/tenant_ver); token sem claims de tenant é negado
      (fail-closed), e a versão ``tenant_ver`` precisa estar atual no Redis;
      vínculo/versão divergentes resultam 403;
    - não consulta a tabela ``User`` (decisão stateless + membership).
    """
    if principal is None:
        return None
    if principal.get("is_admin") is True:
        return principal

    denied = HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail=GATEWAY_OPS_ACCESS_DENIED,
    )
    raw_subject = principal.get("sub")
    if not isinstance(raw_subject, str) or not raw_subject.strip():
        raise denied
    try:
        subject = UUID(raw_subject)
    except ValueError as exc:
        raise denied from exc

    try:
        allowlist = parse_gateway_ops_tenant_allowlist(
            settings.gateway_ops_tenant_allowlist
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Gateway ops allowlist is invalid",
        ) from exc
    if not allowlist:
        raise denied

    memberships = list(
        db.scalars(
            select(TenantUser.tenant_id).where(
                TenantUser.user_id == subject,
                TenantUser.is_gateway_admin.is_(True),
                TenantUser.tenant_id.in_(allowlist),
            )
        ).all()
    )
    if not memberships:
        raise denied

    token_tenants = _token_tenant_ids(principal)
    if not token_tenants:
        raise denied
    candidates = [
        tenant_id for tenant_id in memberships if tenant_id in token_tenants
    ]
    if not candidates:
        raise denied

    for tenant_id in sorted(candidates, key=str):
        try:
            validate_tenant_version(principal, tenant_id, redis)
        except HTTPException as exc:
            if exc.status_code == status.HTTP_401_UNAUTHORIZED:
                # Versão do vínculo revogada/desatualizada: negado no escopo
                # desta operação (403), sem confundir com credencial ausente.
                continue
            raise
        return principal
    raise denied


require_gateway_ops = require_gateway_ops_access
