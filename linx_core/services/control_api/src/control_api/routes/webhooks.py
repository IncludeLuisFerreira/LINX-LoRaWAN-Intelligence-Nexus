"""Rotas internas de configuração de webhooks (#367).

Chamadas apenas pelo integration-edge, sob ``/internal/v1``. A identidade é
revalidada no banco por ``get_revalidated_credential``; o ``app_id`` do path
precisa coincidir com o da credencial, qualquer divergência responde ``404``.

O segredo do webhook é gerado aqui e devolvido **apenas** na criação; a
listagem e as demais respostas nunca expõem a coluna ``secret``.
"""

from __future__ import annotations

import secrets
import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, status
from linx_shared.core.uuid4 import UUID4
from linx_shared.db.base import get_db
from linx_shared.models.api_credential import ApiCredential
from linx_shared.models.webhook_delivery import WebhookDelivery
from linx_shared.models.webhook_endpoint import WebhookEndpoint
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from control_api.require_scope import require_edge_token, require_scope

router = APIRouter(
    prefix="/internal/v1",
    tags=["Internal"],
    dependencies=[Depends(require_edge_token)],
)

DEFAULT_EVENTS = ["up"]


class WebhookEndpointCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str = Field(min_length=1)
    events: list[str] = Field(default_factory=lambda: list(DEFAULT_EVENTS))
    enabled: bool = True


class WebhookEndpointUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str | None = Field(default=None, min_length=1)
    events: list[str] | None = None
    enabled: bool | None = None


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


def _not_found(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail=detail,
    )


def _ensure_app(credential: ApiCredential, app_id: uuid.UUID) -> None:
    """O app do path tem que ser o app da credencial revalidada."""
    if credential.application_id != app_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Application not found!",
        )


def _load_webhook(
    db: Session, app_id: uuid.UUID, webhook_id: uuid.UUID
) -> WebhookEndpoint:
    """Carrega o webhook somente se ele pertence ao app do path."""
    webhook = db.scalar(
        select(WebhookEndpoint).where(
            WebhookEndpoint.id == webhook_id,
            WebhookEndpoint.application_id == app_id,
        )
    )
    if webhook is None:
        raise _not_found("Webhook not found!")
    return webhook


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

    secret = secrets.token_urlsafe(32)
    webhook = WebhookEndpoint(
        application_id=app_id,
        credential_id=credential.id,
        url=payload.url,
        secret=secret.encode("utf-8"),
        events=payload.events,
        enabled=payload.enabled,
    )
    db.add(webhook)
    db.commit()
    db.refresh(webhook)

    return WebhookEndpointCreated(
        **WebhookEndpointResponse.model_validate(webhook).model_dump(),
        secret=secret,
    )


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
    return db.scalars(
        select(WebhookEndpoint)
        .where(WebhookEndpoint.application_id == app_id)
        .order_by(WebhookEndpoint.created_at, WebhookEndpoint.id)
        .offset(skip)
        .limit(limit)
    ).all()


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
    webhook = _load_webhook(db, app_id, webhook_id)

    changes = {
        key: value
        for key, value in payload.model_dump(exclude_unset=True).items()
        if value is not None
    }
    for key, value in changes.items():
        setattr(webhook, key, value)

    db.commit()
    db.refresh(webhook)
    return webhook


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
    webhook = _load_webhook(db, app_id, webhook_id)

    db.delete(webhook)
    db.commit()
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
    # Garante que o webhook pertence ao app do path (senão 404).
    _load_webhook(db, app_id, webhook_id)
    return db.scalars(
        select(WebhookDelivery)
        .where(
            WebhookDelivery.webhook_id == webhook_id,
            WebhookDelivery.application_id == app_id,
        )
        .order_by(WebhookDelivery.created_at.desc(), WebhookDelivery.id)
        .offset(skip)
        .limit(limit)
    ).all()
