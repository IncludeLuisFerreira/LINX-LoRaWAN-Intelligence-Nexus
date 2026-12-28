"""Rotas JWT de configuração de webhooks (#367).

Contrapartida protegida por access token das rotas internas do integration-edge
(``routes/webhooks.py``). O ``app_id`` do path precisa pertencer ao
``tenant_id``; qualquer divergência responde ``404``.

O estado dos webhooks vive no ``telemetry_edge`` do tenant. Estas rotas mantêm
o contrato JWT externo e encaminham as operações via HTTP para o edge do app,
autenticadas por ``X-Edge-Service-Token`` + ``X-Linx-App-Id``. O segredo só é
repassado na resposta de criação; listagens e entregas nunca o expõem.
"""

from __future__ import annotations

import uuid
from typing import Any

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, status
from linx_shared.core.uuid4 import UUID4
from linx_shared.db.base import get_db
from linx_shared.models.application import Application
from linx_shared.models.tenant import Tenant
from linx_shared.security.secrets import derive_app_service_token
from pydantic import ValidationError
from sqlalchemy.orm import Session

from control_api.auth import require_access_token
from control_api.authorization import ensure_tenant_access
from control_api.config import _tenant_edge_base_url, settings
from control_api.routes.webhooks import (
    WebhookDeliveryResponse,
    WebhookEndpointCreate,
    WebhookEndpointCreated,
    WebhookEndpointResponse,
    WebhookEndpointUpdate,
)
from control_api.services.audit_service import (
    actor_from_principal,
    record_audit,
)

router = APIRouter(prefix="/api/v1/tenant", tags=["Webhook"])

EDGE_SERVICE_TOKEN_HEADER = "X-Edge-Service-Token"
APP_ID_HEADER = "X-Linx-App-Id"
WEBHOOKS_PATH = "/internal/v1/webhooks"


def _get_edge_client() -> httpx.Client:
    return httpx.Client(timeout=settings.telemetry_timeout_seconds)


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


def _edge_headers(app_id: uuid.UUID) -> dict[str, str]:
    token = derive_app_service_token(
        str(app_id), (settings.app_service_token_pepper or "").strip()
    )
    return {
        EDGE_SERVICE_TOKEN_HEADER: token,
        APP_ID_HEADER: str(app_id),
    }


def _response_detail(response: httpx.Response, fallback: str) -> str:
    try:
        body = response.json()
    except ValueError:
        return fallback
    if isinstance(body, dict) and isinstance(body.get("detail"), str):
        return body["detail"]
    return fallback


def _proxy(
    method: str,
    url: str,
    *,
    app_id: uuid.UUID,
    expected_status: int,
    json: dict[str, Any] | None = None,
    params: dict[str, Any] | None = None,
    not_found_detail: str = "Webhook not found!",
) -> httpx.Response:
    try:
        with _get_edge_client() as client:
            response = client.request(
                method,
                url,
                json=json,
                params=params,
                headers=_edge_headers(app_id),
            )
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Telemetry edge unavailable",
        ) from exc

    if response.status_code == expected_status:
        return response
    if response.status_code == status.HTTP_404_NOT_FOUND:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=_response_detail(response, not_found_detail),
        )
    if response.status_code in (
        status.HTTP_400_BAD_REQUEST,
        status.HTTP_409_CONFLICT,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
    ):
        raise HTTPException(
            status_code=response.status_code,
            detail=_response_detail(response, "Invalid webhook request"),
        )
    raise HTTPException(
        status_code=status.HTTP_502_BAD_GATEWAY,
        detail="Telemetry edge error",
    )


def _json_body(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Telemetry edge invalid response",
        ) from exc


def _validate(model: Any, data: Any) -> Any:
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Telemetry edge invalid response",
        ) from exc


def _validate_list(model: Any, data: Any) -> list[Any]:
    if not isinstance(data, list):
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Telemetry edge invalid response",
        )
    return [_validate(model, item) for item in data]


@router.post(
    "/{tenant_id}/applications/{app_id}/webhooks",
    status_code=status.HTTP_201_CREATED,
    response_model=WebhookEndpointCreated,
)
def create_webhook(
    tenant_id: UUID4,
    app_id: UUID4,
    payload: WebhookEndpointCreate,
    db: Session = Depends(get_db),
    principal: dict[str, Any] = Depends(require_access_token),
) -> WebhookEndpointCreated:
    _require_tenant(db, tenant_id)
    ensure_tenant_access(principal, tenant_id, write=True)
    _require_application(db, tenant_id, app_id)

    base_url = _tenant_edge_base_url(db, app_id)
    response = _proxy(
        "POST",
        f"{base_url}{WEBHOOKS_PATH}",
        app_id=app_id,
        expected_status=status.HTTP_201_CREATED,
        json=payload.model_dump(),
        not_found_detail="Application not found!",
    )
    created = _validate(WebhookEndpointCreated, _json_body(response))
    record_audit(
        tenant_id=tenant_id,
        actor=actor_from_principal(principal),
        action="create",
        resource_type="webhook",
        resource_id=created.id,
        delta={
            "app_id": str(app_id),
            "events": created.events,
            "enabled": created.enabled,
        },
    )
    return created


@router.get(
    "/{tenant_id}/applications/{app_id}/webhooks",
    status_code=status.HTTP_200_OK,
    response_model=list[WebhookEndpointResponse],
)
def list_webhooks(
    tenant_id: UUID4,
    app_id: UUID4,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=100),
    db: Session = Depends(get_db),
    principal: dict[str, Any] = Depends(require_access_token),
):
    _require_tenant(db, tenant_id)
    ensure_tenant_access(principal, tenant_id)
    _require_application(db, tenant_id, app_id)

    base_url = _tenant_edge_base_url(db, app_id)
    response = _proxy(
        "GET",
        f"{base_url}{WEBHOOKS_PATH}",
        app_id=app_id,
        expected_status=status.HTTP_200_OK,
        params={"skip": skip, "limit": limit},
        not_found_detail="Application not found!",
    )
    return _validate_list(WebhookEndpointResponse, _json_body(response))


@router.patch(
    "/{tenant_id}/applications/{app_id}/webhooks/{webhook_id}",
    status_code=status.HTTP_200_OK,
    response_model=WebhookEndpointResponse,
)
def update_webhook(
    tenant_id: UUID4,
    app_id: UUID4,
    webhook_id: UUID4,
    payload: WebhookEndpointUpdate,
    db: Session = Depends(get_db),
    principal: dict[str, Any] = Depends(require_access_token),
):
    _require_tenant(db, tenant_id)
    ensure_tenant_access(principal, tenant_id, write=True)
    _require_application(db, tenant_id, app_id)

    changes = {
        key: value
        for key, value in payload.model_dump(exclude_unset=True).items()
        if value is not None
    }
    base_url = _tenant_edge_base_url(db, app_id)
    response = _proxy(
        "PATCH",
        f"{base_url}{WEBHOOKS_PATH}/{webhook_id}",
        app_id=app_id,
        expected_status=status.HTTP_200_OK,
        json=changes,
    )
    updated = _validate(WebhookEndpointResponse, _json_body(response))
    record_audit(
        tenant_id=tenant_id,
        actor=actor_from_principal(principal),
        action="update",
        resource_type="webhook",
        resource_id=webhook_id,
        delta={"app_id": str(app_id), **changes},
    )
    return updated


@router.delete(
    "/{tenant_id}/applications/{app_id}/webhooks/{webhook_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_webhook(
    tenant_id: UUID4,
    app_id: UUID4,
    webhook_id: UUID4,
    db: Session = Depends(get_db),
    principal: dict[str, Any] = Depends(require_access_token),
):
    _require_tenant(db, tenant_id)
    ensure_tenant_access(principal, tenant_id, write=True)
    _require_application(db, tenant_id, app_id)

    base_url = _tenant_edge_base_url(db, app_id)
    _proxy(
        "DELETE",
        f"{base_url}{WEBHOOKS_PATH}/{webhook_id}",
        app_id=app_id,
        expected_status=status.HTTP_204_NO_CONTENT,
    )
    record_audit(
        tenant_id=tenant_id,
        actor=actor_from_principal(principal),
        action="delete",
        resource_type="webhook",
        resource_id=webhook_id,
        delta={"app_id": str(app_id)},
    )
    return None


@router.get(
    "/{tenant_id}/applications/{app_id}/webhooks/{webhook_id}/deliveries",
    status_code=status.HTTP_200_OK,
    response_model=list[WebhookDeliveryResponse],
)
def list_webhook_deliveries(
    tenant_id: UUID4,
    app_id: UUID4,
    webhook_id: UUID4,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=100),
    db: Session = Depends(get_db),
    principal: dict[str, Any] = Depends(require_access_token),
):
    _require_tenant(db, tenant_id)
    ensure_tenant_access(principal, tenant_id)
    _require_application(db, tenant_id, app_id)

    base_url = _tenant_edge_base_url(db, app_id)
    response = _proxy(
        "GET",
        f"{base_url}{WEBHOOKS_PATH}/{webhook_id}/deliveries",
        app_id=app_id,
        expected_status=status.HTTP_200_OK,
        params={"skip": skip, "limit": limit},
    )
    return _validate_list(WebhookDeliveryResponse, _json_body(response))
