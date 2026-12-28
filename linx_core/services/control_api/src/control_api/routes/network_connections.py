"""Rotas JWT de gestão das conexões southbound (#376).

O ``ingest_token`` completo só aparece na criação e na rotação. A listagem
devolve o config mascarado (tokens como ``***``), nunca o blob criptografado.
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from linx_shared.core.uuid4 import UUID4
from linx_shared.db.base import get_db
from linx_shared.models.application import Application
from linx_shared.models.network_connection import NetworkConnection
from linx_shared.models.tenant import Tenant
from linx_shared.schemas.network_connection import (
    NetworkConnectionCreate,
    NetworkConnectionResponse,
)
from sqlalchemy.orm import Session

from control_api.auth import require_access_token
from control_api.authorization import ensure_tenant_access
from control_api.services.audit_service import (
    actor_from_principal,
    record_audit,
)
from control_api.services.network_connection_service import (
    NetworkConnectionError,
    NetworkConnectionService,
    decrypt_config,
    get_network_connection_service,
)

router = APIRouter(prefix="/api/v1/tenant", tags=["NetworkConnection"])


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


def _raised(exc: NetworkConnectionError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=str(exc))


def _response(
    connection: NetworkConnection, ingest_token: str | None = None
) -> NetworkConnectionResponse:
    return NetworkConnectionResponse.from_connection(
        connection,
        config=decrypt_config(connection),
        ingest_token=ingest_token,
    )


@router.post(
    "/{tenant_id}/applications/{app_id}/network-connections",
    status_code=status.HTTP_201_CREATED,
    response_model=NetworkConnectionResponse,
)
def create_network_connection(
    tenant_id: UUID4,
    app_id: UUID4,
    payload: NetworkConnectionCreate,
    db: Session = Depends(get_db),
    principal: dict[str, Any] = Depends(require_access_token),
    service: NetworkConnectionService = Depends(
        get_network_connection_service
    ),
) -> NetworkConnectionResponse:
    _require_tenant(db, tenant_id)
    ensure_tenant_access(principal, tenant_id, write=True)
    _require_application(db, tenant_id, app_id)

    try:
        connection, token = service.create(
            db,
            tenant_id=tenant_id,
            app_id=app_id,
            payload=payload,
        )
    except NetworkConnectionError as exc:
        raise _raised(exc) from exc
    record_audit(
        tenant_id=tenant_id,
        actor=actor_from_principal(principal),
        action="create",
        resource_type="network_connection",
        resource_id=connection.id,
        delta={
            "app_id": str(app_id),
            "name": connection.name,
            "provider_type": connection.provider_type,
            "is_default": connection.is_default,
        },
    )
    return _response(connection, token)


@router.get(
    "/{tenant_id}/applications/{app_id}/network-connections",
    status_code=status.HTTP_200_OK,
    response_model=list[NetworkConnectionResponse],
    response_model_exclude_none=True,
)
def list_network_connections(
    tenant_id: UUID4,
    app_id: UUID4,
    db: Session = Depends(get_db),
    principal: dict[str, Any] = Depends(require_access_token),
    service: NetworkConnectionService = Depends(
        get_network_connection_service
    ),
) -> list[NetworkConnectionResponse]:
    _require_tenant(db, tenant_id)
    ensure_tenant_access(principal, tenant_id)
    _require_application(db, tenant_id, app_id)
    return [_response(item) for item in service.list(db, app_id)]


@router.post(
    "/{tenant_id}/applications/{app_id}/network-connections/"
    "{connection_id}/rotate-ingest-token",
    status_code=status.HTTP_200_OK,
    response_model=NetworkConnectionResponse,
)
def rotate_ingest_token(
    tenant_id: UUID4,
    app_id: UUID4,
    connection_id: UUID4,
    db: Session = Depends(get_db),
    principal: dict[str, Any] = Depends(require_access_token),
    service: NetworkConnectionService = Depends(
        get_network_connection_service
    ),
) -> NetworkConnectionResponse:
    _require_tenant(db, tenant_id)
    ensure_tenant_access(principal, tenant_id, write=True)
    _require_application(db, tenant_id, app_id)

    try:
        connection, token = service.rotate_ingest_token(
            db, app_id, connection_id
        )
    except NetworkConnectionError as exc:
        raise _raised(exc) from exc
    record_audit(
        tenant_id=tenant_id,
        actor=actor_from_principal(principal),
        action="rotate",
        resource_type="network_connection",
        resource_id=connection.id,
        delta={"app_id": str(app_id), "field": "ingest_token"},
    )
    return _response(connection, token)


@router.delete(
    "/{tenant_id}/applications/{app_id}/network-connections/"
    "{connection_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_network_connection(
    tenant_id: UUID4,
    app_id: UUID4,
    connection_id: UUID4,
    db: Session = Depends(get_db),
    principal: dict[str, Any] = Depends(require_access_token),
    service: NetworkConnectionService = Depends(
        get_network_connection_service
    ),
) -> None:
    _require_tenant(db, tenant_id)
    ensure_tenant_access(principal, tenant_id, write=True)
    _require_application(db, tenant_id, app_id)

    try:
        service.delete(db, app_id, connection_id)
    except NetworkConnectionError as exc:
        raise _raised(exc) from exc
    record_audit(
        tenant_id=tenant_id,
        actor=actor_from_principal(principal),
        action="delete",
        resource_type="network_connection",
        resource_id=connection_id,
        delta={"app_id": str(app_id)},
    )
    return None
