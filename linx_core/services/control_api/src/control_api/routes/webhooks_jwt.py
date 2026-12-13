"""Rotas JWT de configuração de webhooks (#367).

Contrapartida protegida por access token das rotas internas do integration-edge
(``routes/webhooks.py``). O ``app_id`` do path precisa pertencer ao
``tenant_id``; qualquer divergência responde ``404``. O webhook também precisa
pertencer ao app.

O segredo é gerado aqui e devolvido **apenas** na criação; a listagem, a
atualização e as entregas nunca expõem a coluna ``secret``.
"""

from __future__ import annotations

import secrets
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from linx_shared.core.uuid4 import UUID4
from linx_shared.db.base import get_db
from linx_shared.models.application import Application
from linx_shared.models.tenant import Tenant
from linx_shared.models.webhook_delivery import WebhookDelivery
from linx_shared.models.webhook_endpoint import WebhookEndpoint
from sqlalchemy import select
from sqlalchemy.orm import Session

from control_api.auth import require_access_token
from control_api.authorization import ensure_tenant_access
from control_api.routes.webhooks import (
    WebhookDeliveryResponse,
    WebhookEndpointCreate,
    WebhookEndpointCreated,
    WebhookEndpointResponse,
    WebhookEndpointUpdate,
    _load_webhook,
)

router = APIRouter(prefix="/api/v1/tenant", tags=["Webhook"])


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

    secret = secrets.token_urlsafe(32)
    webhook = WebhookEndpoint(
        application_id=app_id,
        credential_id=None,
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

    return db.scalars(
        select(WebhookEndpoint)
        .where(WebhookEndpoint.application_id == app_id)
        .order_by(WebhookEndpoint.created_at, WebhookEndpoint.id)
        .offset(skip)
        .limit(limit)
    ).all()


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
    webhook = _load_webhook(db, app_id, webhook_id)

    db.delete(webhook)
    db.commit()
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
