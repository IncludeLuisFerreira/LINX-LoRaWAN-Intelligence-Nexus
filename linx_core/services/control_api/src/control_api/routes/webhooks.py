"""Rotas internas de configuração de webhooks (#367).

Chamadas apenas pelo integration-edge, sob ``/internal/v1``. A identidade é
revalidada no banco por ``get_revalidated_credential``; o ``app_id`` do path
precisa coincidir com o da credencial, qualquer divergência responde ``404``.

O estado dos webhooks vive no ``telemetry_edge`` do tenant. Estas rotas mantêm
o contrato interno e encaminham as operações via HTTP para o edge do app,
autenticadas por ``X-Edge-Service-Token`` + ``X-Linx-App-Id``; nenhuma linha
de webhook é gravada no Postgres central.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

import httpx
from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
    Query,
    Response,
    status,
)
from linx_shared.core.uuid4 import UUID4
from linx_shared.db.base import get_db
from linx_shared.models.api_credential import ApiCredential
from linx_shared.models.application import Application
from linx_shared.security.egress import (
    OutboundURLError,
    resolve_outbound_target,
    validate_outbound_url,
)
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.orm import Session

from control_api.config import _tenant_edge_base_url, settings
from control_api.edge_proxy import (
    WEBHOOKS_PATH,
    json_body,
    proxy_request,
    response_detail,
    validate,
    validate_list,
)
from control_api.require_scope import require_edge_token, require_scope
from control_api.services.audit_service import (
    actor_from_edge,
    record_audit,
)

router = APIRouter(
    prefix="/internal/v1",
    tags=["Internal"],
    dependencies=[Depends(require_edge_token)],
)

DEFAULT_EVENTS = ["up"]


def _ensure_public_destination(url: str) -> None:
    """Valida sintaxe e resolução DNS pública antes de encaminhar ao edge."""
    try:
        resolve_outbound_target(url)
    except OutboundURLError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc


class WebhookEndpointCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str = Field(min_length=1)
    events: list[str] = Field(default_factory=lambda: list(DEFAULT_EVENTS))
    enabled: bool = True

    @field_validator("url")
    @classmethod
    def _validate_url(cls, value: str) -> str:
        return validate_outbound_url(value)


class WebhookEndpointUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str | None = Field(default=None, min_length=1)
    events: list[str] | None = None
    enabled: bool | None = None

    @field_validator("url")
    @classmethod
    def _validate_url(cls, value: str | None) -> str | None:
        return validate_outbound_url(value) if value is not None else None


class WebhookEndpointResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID4
    application_id: UUID4
    url: str
    events: list[str]
    enabled: bool
    created_at: datetime
    updated_at: datetime


class WebhookEndpointCreated(WebhookEndpointResponse):
    """Resposta de criação: único momento em que o segredo é exibido."""

    secret: str


class WebhookSecretRotated(WebhookEndpointResponse):
    secret: str
    previous_secret_expires_at: datetime | None = None


class WebhookReplayResponse(BaseModel):
    replay_id: UUID4
    delivery: WebhookDeliveryResponse
    idempotent_replay: bool = False


class WebhookDeliveryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    webhook_id: UUID4
    application_id: UUID4
    event_id: UUID4
    event_type: str
    status: str
    attempts: int
    last_status_code: int | None
    last_error: str | None
    next_attempt_at: datetime | None
    created_at: datetime
    completed_at: datetime | None


def _get_edge_client() -> httpx.Client:
    return httpx.Client(timeout=settings.telemetry_timeout_seconds)


def _ensure_app(credential: ApiCredential, app_id: uuid.UUID) -> None:
    """O app do path tem que ser o app da credencial revalidada."""
    if credential.application_id != app_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Application not found!",
        )


def _tenant_id_for_app(db: Session, app_id: uuid.UUID) -> uuid.UUID:
    application = db.get(Application, app_id)
    if application is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Application not found!",
        )
    return application.tenant_id


def _proxy(
    method: str,
    path: str,
    *,
    app_id: uuid.UUID,
    db: Session,
    expected_status: int,
    json: dict[str, Any] | None = None,
    params: dict[str, Any] | None = None,
    not_found_detail: str = "Webhook not found!",
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    base_url = _tenant_edge_base_url(db, app_id)
    if headers:
        from control_api.edge_proxy import edge_headers

        merged = edge_headers(app_id, settings.app_service_token_pepper)
        merged.update(headers)
        try:
            with _get_edge_client() as client:
                response = client.request(
                    method,
                    f"{base_url}{path}",
                    json=json,
                    params=params,
                    headers=merged,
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
                detail=response_detail(response, not_found_detail),
            )
        if response.status_code in (
            status.HTTP_400_BAD_REQUEST,
            status.HTTP_409_CONFLICT,
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            status.HTTP_429_TOO_MANY_REQUESTS,
        ):
            raise HTTPException(
                status_code=response.status_code,
                detail=response_detail(response, "Invalid webhook request"),
            )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Telemetry edge error",
        )
    return proxy_request(
        method,
        f"{base_url}{path}",
        app_id=app_id,
        app_service_token_pepper=settings.app_service_token_pepper,
        client_factory=_get_edge_client,
        expected_status=expected_status,
        json=json,
        params=params,
        not_found_detail=not_found_detail,
    )


@router.post(
    "/apps/{app_id}/webhooks",
    status_code=status.HTTP_201_CREATED,
    response_model=WebhookEndpointCreated,
)
def create_webhook(
    app_id: UUID4,
    payload: WebhookEndpointCreate,
    db: Session = Depends(get_db),
    credential: ApiCredential = Depends(require_scope("webhooks:write")),
) -> WebhookEndpointCreated:
    _ensure_app(credential, app_id)
    _ensure_public_destination(payload.url)
    response = _proxy(
        "POST",
        WEBHOOKS_PATH,
        app_id=app_id,
        db=db,
        expected_status=status.HTTP_201_CREATED,
        json=payload.model_dump(),
        not_found_detail="Application not found!",
    )
    created = validate(WebhookEndpointCreated, json_body(response))
    record_audit(
        tenant_id=_tenant_id_for_app(db, app_id),
        actor=actor_from_edge(credential, app_id=app_id),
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
    "/apps/{app_id}/webhooks",
    status_code=status.HTTP_200_OK,
    response_model=list[WebhookEndpointResponse],
)
def list_webhooks(
    app_id: UUID4,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=100),
    db: Session = Depends(get_db),
    credential: ApiCredential = Depends(require_scope("webhooks:read")),
):
    _ensure_app(credential, app_id)
    response = _proxy(
        "GET",
        WEBHOOKS_PATH,
        app_id=app_id,
        db=db,
        expected_status=status.HTTP_200_OK,
        params={"skip": skip, "limit": limit},
        not_found_detail="Application not found!",
    )
    return validate_list(WebhookEndpointResponse, json_body(response))


@router.patch(
    "/apps/{app_id}/webhooks/{webhook_id}",
    status_code=status.HTTP_200_OK,
    response_model=WebhookEndpointResponse,
)
def update_webhook(
    app_id: UUID4,
    webhook_id: UUID4,
    payload: WebhookEndpointUpdate,
    db: Session = Depends(get_db),
    credential: ApiCredential = Depends(require_scope("webhooks:write")),
):
    _ensure_app(credential, app_id)
    changes = {
        key: value
        for key, value in payload.model_dump(exclude_unset=True).items()
        if value is not None
    }
    if "url" in changes:
        _ensure_public_destination(changes["url"])
    response = _proxy(
        "PATCH",
        f"{WEBHOOKS_PATH}/{webhook_id}",
        app_id=app_id,
        db=db,
        expected_status=status.HTTP_200_OK,
        json=changes,
    )
    updated = validate(WebhookEndpointResponse, json_body(response))
    record_audit(
        tenant_id=_tenant_id_for_app(db, app_id),
        actor=actor_from_edge(credential, app_id=app_id),
        action="update",
        resource_type="webhook",
        resource_id=webhook_id,
        delta={"app_id": str(app_id), **changes},
    )
    return updated


@router.delete(
    "/apps/{app_id}/webhooks/{webhook_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_webhook(
    app_id: UUID4,
    webhook_id: UUID4,
    db: Session = Depends(get_db),
    credential: ApiCredential = Depends(require_scope("webhooks:write")),
):
    _ensure_app(credential, app_id)
    _proxy(
        "DELETE",
        f"{WEBHOOKS_PATH}/{webhook_id}",
        app_id=app_id,
        db=db,
        expected_status=status.HTTP_204_NO_CONTENT,
    )
    record_audit(
        tenant_id=_tenant_id_for_app(db, app_id),
        actor=actor_from_edge(credential, app_id=app_id),
        action="delete",
        resource_type="webhook",
        resource_id=webhook_id,
        delta={"app_id": str(app_id)},
    )
    return None


@router.get(
    "/apps/{app_id}/webhooks/{webhook_id}/deliveries",
    status_code=status.HTTP_200_OK,
    response_model=list[WebhookDeliveryResponse],
)
def list_webhook_deliveries(
    app_id: UUID4,
    webhook_id: UUID4,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=100),
    db: Session = Depends(get_db),
    credential: ApiCredential = Depends(require_scope("webhooks:read")),
):
    _ensure_app(credential, app_id)
    response = _proxy(
        "GET",
        f"{WEBHOOKS_PATH}/{webhook_id}/deliveries",
        app_id=app_id,
        db=db,
        expected_status=status.HTTP_200_OK,
        params={"skip": skip, "limit": limit},
    )
    return validate_list(WebhookDeliveryResponse, json_body(response))


@router.post(
    "/apps/{app_id}/webhooks/{webhook_id}/rotate-secret",
    status_code=status.HTTP_200_OK,
    response_model=WebhookSecretRotated,
)
def rotate_webhook_secret(
    app_id: UUID4,
    webhook_id: UUID4,
    response: Response,
    db: Session = Depends(get_db),
    credential: ApiCredential = Depends(require_scope("webhooks:write")),
):
    _ensure_app(credential, app_id)
    edge_response = _proxy(
        "POST",
        f"{WEBHOOKS_PATH}/{webhook_id}/rotate-secret",
        app_id=app_id,
        db=db,
        expected_status=status.HTTP_200_OK,
    )
    response.headers["Cache-Control"] = (
        edge_response.headers.get("cache-control") or "no-store"
    )
    rotated = validate(WebhookSecretRotated, json_body(edge_response))
    record_audit(
        tenant_id=_tenant_id_for_app(db, app_id),
        actor=actor_from_edge(credential, app_id=app_id),
        action="rotate",
        resource_type="webhook",
        resource_id=webhook_id,
        delta={"app_id": str(app_id), "field": "secret"},
    )
    return rotated


@router.post(
    "/apps/{app_id}/webhooks/{webhook_id}/deliveries/{delivery_id}/replay",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=WebhookReplayResponse,
)
def replay_webhook_delivery(
    app_id: UUID4,
    webhook_id: UUID4,
    delivery_id: int,
    db: Session = Depends(get_db),
    credential: ApiCredential = Depends(require_scope("webhooks:write")),
    idempotency_key: str | None = Header(
        default=None, alias="Idempotency-Key"
    ),
):
    _ensure_app(credential, app_id)
    headers = {}
    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key
    response = _proxy(
        "POST",
        f"{WEBHOOKS_PATH}/{webhook_id}/deliveries/{delivery_id}/replay",
        app_id=app_id,
        db=db,
        expected_status=status.HTTP_202_ACCEPTED,
        headers=headers or None,
    )
    replayed = validate(WebhookReplayResponse, json_body(response))
    record_audit(
        tenant_id=_tenant_id_for_app(db, app_id),
        actor=actor_from_edge(credential, app_id=app_id),
        action="replay",
        resource_type="webhook_delivery",
        resource_id=delivery_id,
        delta={
            "app_id": str(app_id),
            "webhook_id": str(webhook_id),
        },
    )
    return replayed


@router.get(
    "/apps/{app_id}/webhooks/{webhook_id}/dlq",
    status_code=status.HTTP_200_OK,
)
def list_webhook_dlq(
    app_id: UUID4,
    webhook_id: UUID4,
    db: Session = Depends(get_db),
    credential: ApiCredential = Depends(require_scope("webhooks:read")),
):
    _ensure_app(credential, app_id)
    response = _proxy(
        "GET",
        f"{WEBHOOKS_PATH}/{webhook_id}/dlq",
        app_id=app_id,
        db=db,
        expected_status=status.HTTP_200_OK,
    )
    return json_body(response)
