"""Rotas externas de conexões southbound (#376).

Escopos ``network:read``/``network:write``. O ``app_id`` do path precisa ser
o da chave; divergência responde ``404`` sem vazar outra aplicação.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from linx_shared.core.uuid4 import UUID4
from linx_shared.db.base import get_db
from linx_shared.models.api_credential import ApiCredential
from linx_shared.schemas.network_connection import (
    NetworkConnectionCreate,
    NetworkConnectionResponse,
)
from sqlalchemy.orm import Session

from control_api.auth import require_external_scope
from control_api.routes.external.apps import ensure_app, load_app
from control_api.routes.external.audit import audit_external_request
from control_api.services.audit_service import (
    actor_from_credential,
    record_audit,
)
from control_api.services.network_connection_service import (
    NetworkConnectionError,
    NetworkConnectionService,
    decrypt_config,
    get_network_connection_service,
)

router = APIRouter(tags=["External"])


def _raised(exc: NetworkConnectionError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=str(exc))


def _response(connection, ingest_token=None) -> NetworkConnectionResponse:
    return NetworkConnectionResponse.from_connection(
        connection,
        config=decrypt_config(connection),
        ingest_token=ingest_token,
    )


@router.get(
    "/apps/{app_id}/network-connections",
    status_code=status.HTTP_200_OK,
    response_model=list[NetworkConnectionResponse],
    response_model_exclude_none=True,
)
def list_network_connections(
    app_id: UUID4,
    db: Session = Depends(get_db),
    credential: ApiCredential = Depends(
        require_external_scope("network:read")
    ),
    _audit: None = Depends(audit_external_request),
    service: NetworkConnectionService = Depends(
        get_network_connection_service
    ),
) -> list[NetworkConnectionResponse]:
    ensure_app(credential, app_id)
    load_app(db, app_id)
    return [_response(item) for item in service.list(db, app_id)]


@router.post(
    "/apps/{app_id}/network-connections",
    status_code=status.HTTP_201_CREATED,
    response_model=NetworkConnectionResponse,
)
def create_network_connection(
    app_id: UUID4,
    payload: NetworkConnectionCreate,
    db: Session = Depends(get_db),
    credential: ApiCredential = Depends(
        require_external_scope("network:write")
    ),
    _audit: None = Depends(audit_external_request),
    service: NetworkConnectionService = Depends(
        get_network_connection_service
    ),
) -> NetworkConnectionResponse:
    ensure_app(credential, app_id)
    application = load_app(db, app_id)

    try:
        connection, token = service.create(
            db,
            tenant_id=application.tenant_id,
            app_id=app_id,
            payload=payload,
        )
    except NetworkConnectionError as exc:
        raise _raised(exc) from exc
    record_audit(
        tenant_id=application.tenant_id,
        actor=actor_from_credential(credential),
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


@router.post(
    "/apps/{app_id}/network-connections/{connection_id}"
    "/rotate-ingest-token",
    status_code=status.HTTP_200_OK,
    response_model=NetworkConnectionResponse,
)
def rotate_ingest_token(
    app_id: UUID4,
    connection_id: UUID4,
    db: Session = Depends(get_db),
    credential: ApiCredential = Depends(
        require_external_scope("network:write")
    ),
    _audit: None = Depends(audit_external_request),
    service: NetworkConnectionService = Depends(
        get_network_connection_service
    ),
) -> NetworkConnectionResponse:
    ensure_app(credential, app_id)
    application = load_app(db, app_id)

    try:
        connection, token = service.rotate_ingest_token(
            db, app_id, connection_id
        )
    except NetworkConnectionError as exc:
        raise _raised(exc) from exc
    record_audit(
        tenant_id=application.tenant_id,
        actor=actor_from_credential(credential),
        action="rotate",
        resource_type="network_connection",
        resource_id=connection.id,
        delta={"app_id": str(app_id), "field": "ingest_token"},
    )
    return _response(connection, token)


@router.delete(
    "/apps/{app_id}/network-connections/{connection_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_network_connection(
    app_id: UUID4,
    connection_id: UUID4,
    db: Session = Depends(get_db),
    credential: ApiCredential = Depends(
        require_external_scope("network:write")
    ),
    _audit: None = Depends(audit_external_request),
    service: NetworkConnectionService = Depends(
        get_network_connection_service
    ),
) -> None:
    ensure_app(credential, app_id)
    application = load_app(db, app_id)

    try:
        service.delete(db, app_id, connection_id)
    except NetworkConnectionError as exc:
        raise _raised(exc) from exc
    record_audit(
        tenant_id=application.tenant_id,
        actor=actor_from_credential(credential),
        action="delete",
        resource_type="network_connection",
        resource_id=connection_id,
        delta={"app_id": str(app_id)},
    )
    return None
