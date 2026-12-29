"""Resolução de device por DevEUI com escopo de aplicação/tenant (#445)."""

from __future__ import annotations

import re
import uuid
from typing import Any

from fastapi import HTTPException, status
from linx_shared.models.application import Application
from linx_shared.models.device import Device
from sqlalchemy import select
from sqlalchemy.orm import Session

_TENANT_PERMISSION = re.compile(
    r"^tenant:([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}):(read|admin)$"
)


def principal_tenant_ids(
    principal: dict[str, Any] | None,
) -> set[uuid.UUID] | None:
    """Tenants que o principal pode acessar; ``None`` = sem restrição."""
    if principal is None or principal.get("is_admin") is True:
        return None
    allowed: set[uuid.UUID] = set()
    for permission in principal.get("permissions") or []:
        if not isinstance(permission, str):
            continue
        match = _TENANT_PERMISSION.match(permission)
        if match is not None:
            allowed.add(uuid.UUID(match.group(1)))
    return allowed


def resolve_device_for_principal(
    db: Session,
    dev_eui: str,
    principal: dict[str, Any] | None,
) -> tuple[Device, Application]:
    """Resolve DevEUI dentro dos apps/tenants do principal.

    O DevEUI não é global desde #445: a mesma EUI pode existir em apps
    diferentes. Sem filtro de app no path/query, restringe-se aos tenants
    das permissões do principal e rejeita ambiguidade com 409.
    """
    normalized = dev_eui.strip().lower()
    raw_rows = db.execute(
        select(Device, Application)
        .join(Application, Device.app_id == Application.id)
        .where(Device.dev_eui == normalized)
        .order_by(Device.created_at, Device.id)
    ).all()
    rows = [(row[0], row[1]) for row in raw_rows]
    if not rows:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Device not found!",
        )

    allowed = principal_tenant_ids(principal)
    if allowed is not None:
        rows = [
            (device, application)
            for device, application in rows
            if application.tenant_id in allowed
        ]
        if not rows:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Tenant access denied",
            )

    if len(rows) > 1:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Multiple devices found for this dev_eui!",
        )
    return rows[0]
