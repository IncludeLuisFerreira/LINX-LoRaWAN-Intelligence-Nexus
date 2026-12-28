"""Rotas administrativas de webhooks no telemetry_edge do tenant.

Cada tenant serve apenas o próprio ``APP_ID``. As chamadas chegam do
``control_api`` com ``X-Edge-Service-Token`` e ``X-Linx-App-Id``; o app do
header precisa bater com o app do processo, senão a resposta é ``404`` para
não revelar recursos de outra aplicação.

O segredo do webhook é gerado aqui e devolvido **apenas** na criação; listagem,
atualização e entregas nunca expõem ``secret``.
"""

from __future__ import annotations

import logging
import secrets
import uuid
from datetime import datetime, timezone
from typing import Any, NoReturn, Protocol

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from linx_shared.core.uuid4 import UUID4
from linx_shared.models.webhook_endpoint import WebhookEndpoint
from linx_shared.security.egress import (
    OutboundURLError,
    resolve_outbound_target_async,
    validate_outbound_url,
)
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    async_sessionmaker,
    create_async_engine,
)

from telemetry_edge import config as config_module
from telemetry_edge.auth import (
    APP_ID_HEADER,
    EDGE_SERVICE_TOKEN_HEADER,
    same_app,
)
from telemetry_edge.config import ConsumerSettings
from telemetry_edge.webhook_delivery import DeliveryRecord
from telemetry_edge.webhook_dispatch import (
    WebhookDeliveryModel,
    WebhookEndpointModel,
    _async_database_url,
    _to_endpoint,
    _to_record,
)

logger = logging.getLogger(__name__)

DEFAULT_EVENTS = ["up"]

router = APIRouter(prefix="/internal/v1", tags=["WebhookAdmin"])


async def _ensure_public_destination(url: str) -> None:
    """Valida sintaxe e resolução DNS pública antes de persistir a URL."""
    try:
        await resolve_outbound_target_async(url)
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
    application_id: UUID4 | None = None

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


def _settings_for_request(request: Request) -> ConsumerSettings:
    configured = getattr(request.app.state, "settings", None)
    if isinstance(configured, ConsumerSettings):
        return configured
    return config_module.settings


def _unauthorized() -> NoReturn:
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
    )


def _not_found() -> NoReturn:
    raise HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail="Application not found!",
    )


def _webhook_not_found() -> NoReturn:
    raise HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail="Webhook not found!",
    )


async def require_admin_app(request: Request) -> uuid.UUID:
    """Autentica serviço do edge e devolve o app do tenant isolado."""
    app_settings = _settings_for_request(request)
    expected = (app_settings.app_service_token or "").strip()
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Application service token is not configured",
        )
    header_app = request.headers.get(APP_ID_HEADER)
    if header_app is None:
        _unauthorized()
    if not same_app(header_app, app_settings.app_id):
        _not_found()
    token = request.headers.get(EDGE_SERVICE_TOKEN_HEADER)
    if token is None or not secrets.compare_digest(
        token.encode("utf-8"), expected.encode("utf-8")
    ):
        _unauthorized()
    try:
        return uuid.UUID(str(header_app))
    except (TypeError, ValueError):
        _not_found()


class WebhookAdminRepository(Protocol):
    """Persistência administrativa no banco local do tenant."""

    async def create_endpoint(
        self,
        *,
        application_id: uuid.UUID,
        url: str,
        secret: bytes,
        events: list[str],
        enabled: bool,
    ) -> WebhookEndpoint:
        """Insere um endpoint e devolve o registro persistido."""

    async def list_endpoints(
        self, application_id: uuid.UUID, *, skip: int, limit: int
    ) -> list[WebhookEndpoint]:
        """Lista endpoints da aplicação."""

    async def get_endpoint(
        self, application_id: uuid.UUID, webhook_id: uuid.UUID
    ) -> WebhookEndpoint | None:
        """Carrega um endpoint somente se pertencer à aplicação."""

    async def update_endpoint(
        self,
        application_id: uuid.UUID,
        webhook_id: uuid.UUID,
        changes: dict[str, Any],
    ) -> WebhookEndpoint | None:
        """Atualiza um endpoint da aplicação."""

    async def delete_endpoint(
        self, application_id: uuid.UUID, webhook_id: uuid.UUID
    ) -> bool:
        """Remove um endpoint da aplicação; ``False`` se não existir."""

    async def list_deliveries(
        self,
        application_id: uuid.UUID,
        webhook_id: uuid.UUID,
        *,
        skip: int,
        limit: int,
    ) -> list[DeliveryRecord]:
        """Lista entregas do webhook na aplicação."""


class SqlAlchemyWebhookAdminRepository:
    """Implementação SQLAlchemy async nas tabelas locais do tenant."""

    def __init__(self, database_url: str) -> None:
        self._database_url = _async_database_url(database_url)
        self._engine: AsyncEngine | None = None
        self._sessions: async_sessionmaker | None = None

    async def connect(self) -> None:
        if self._engine is None:
            self._engine = create_async_engine(
                self._database_url,
                pool_pre_ping=True,
            )
            self._sessions = async_sessionmaker(
                self._engine,
                expire_on_commit=False,
            )

    async def close(self) -> None:
        if self._engine is not None:
            await self._engine.dispose()
            self._engine = None
            self._sessions = None

    def _require_sessions(self) -> async_sessionmaker:
        if self._sessions is None:
            raise RuntimeError(
                "SqlAlchemyWebhookAdminRepository.connect() não foi chamado"
            )
        return self._sessions

    async def create_endpoint(
        self,
        *,
        application_id: uuid.UUID,
        url: str,
        secret: bytes,
        events: list[str],
        enabled: bool,
    ) -> WebhookEndpoint:
        session_factory = self._require_sessions()
        now = datetime.now(timezone.utc)
        row = WebhookEndpointModel(
            id=uuid.uuid4(),
            application_id=application_id,
            credential_id=None,
            url=url,
            secret=secret,
            events=list(events),
            enabled=enabled,
            created_at=now,
            updated_at=now,
        )
        async with session_factory() as session:
            session.add(row)
            await session.commit()
            await session.refresh(row)
            return _to_endpoint(row)

    async def list_endpoints(
        self, application_id: uuid.UUID, *, skip: int, limit: int
    ) -> list[WebhookEndpoint]:
        session_factory = self._require_sessions()
        async with session_factory() as session:
            result = await session.scalars(
                select(WebhookEndpointModel)
                .where(WebhookEndpointModel.application_id == application_id)
                .order_by(
                    WebhookEndpointModel.created_at,
                    WebhookEndpointModel.id,
                )
                .offset(skip)
                .limit(limit)
            )
            return [_to_endpoint(row) for row in result.all()]

    async def get_endpoint(
        self, application_id: uuid.UUID, webhook_id: uuid.UUID
    ) -> WebhookEndpoint | None:
        session_factory = self._require_sessions()
        async with session_factory() as session:
            row = await session.scalar(
                select(WebhookEndpointModel).where(
                    WebhookEndpointModel.id == webhook_id,
                    WebhookEndpointModel.application_id == application_id,
                )
            )
            return _to_endpoint(row) if row is not None else None

    async def update_endpoint(
        self,
        application_id: uuid.UUID,
        webhook_id: uuid.UUID,
        changes: dict[str, Any],
    ) -> WebhookEndpoint | None:
        session_factory = self._require_sessions()
        async with session_factory() as session:
            row = await session.scalar(
                select(WebhookEndpointModel).where(
                    WebhookEndpointModel.id == webhook_id,
                    WebhookEndpointModel.application_id == application_id,
                )
            )
            if row is None:
                return None
            for key in ("url", "events", "enabled"):
                if key in changes:
                    setattr(row, key, changes[key])
            row.updated_at = datetime.now(timezone.utc)
            await session.commit()
            await session.refresh(row)
            return _to_endpoint(row)

    async def delete_endpoint(
        self, application_id: uuid.UUID, webhook_id: uuid.UUID
    ) -> bool:
        session_factory = self._require_sessions()
        async with session_factory() as session:
            row = await session.scalar(
                select(WebhookEndpointModel).where(
                    WebhookEndpointModel.id == webhook_id,
                    WebhookEndpointModel.application_id == application_id,
                )
            )
            if row is None:
                return False
            await session.delete(row)
            await session.commit()
            return True

    async def list_deliveries(
        self,
        application_id: uuid.UUID,
        webhook_id: uuid.UUID,
        *,
        skip: int,
        limit: int,
    ) -> list[DeliveryRecord]:
        session_factory = self._require_sessions()
        async with session_factory() as session:
            result = await session.scalars(
                select(WebhookDeliveryModel)
                .where(
                    WebhookDeliveryModel.webhook_id == webhook_id,
                    WebhookDeliveryModel.application_id == application_id,
                )
                .order_by(
                    WebhookDeliveryModel.created_at.desc(),
                    WebhookDeliveryModel.id,
                )
                .offset(skip)
                .limit(limit)
            )
            return [_to_record(row) for row in result.all()]


def _require_repository(request: Request) -> WebhookAdminRepository:
    repository = getattr(request.app.state, "webhook_admin_repository", None)
    if repository is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Webhook admin unavailable",
        )
    return repository


@router.post(
    "/webhooks",
    status_code=status.HTTP_201_CREATED,
    response_model=WebhookEndpointCreated,
)
async def create_webhook(
    payload: WebhookEndpointCreate,
    app_id: uuid.UUID = Depends(require_admin_app),
    repository: WebhookAdminRepository = Depends(_require_repository),
) -> WebhookEndpointCreated:
    if payload.application_id is not None and (
        payload.application_id != app_id
    ):
        _not_found()

    await _ensure_public_destination(payload.url)
    secret = secrets.token_urlsafe(32)
    webhook = await repository.create_endpoint(
        application_id=app_id,
        url=payload.url,
        secret=secret.encode("utf-8"),
        events=list(payload.events),
        enabled=payload.enabled,
    )
    return WebhookEndpointCreated(
        **WebhookEndpointResponse.model_validate(webhook).model_dump(),
        secret=secret,
    )


@router.get(
    "/webhooks",
    status_code=status.HTTP_200_OK,
    response_model=list[WebhookEndpointResponse],
)
async def list_webhooks(
    app_id: uuid.UUID = Depends(require_admin_app),
    repository: WebhookAdminRepository = Depends(_require_repository),
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=100),
):
    return await repository.list_endpoints(app_id, skip=skip, limit=limit)


@router.patch(
    "/webhooks/{webhook_id}",
    status_code=status.HTTP_200_OK,
    response_model=WebhookEndpointResponse,
)
async def update_webhook(
    webhook_id: UUID4,
    payload: WebhookEndpointUpdate,
    app_id: uuid.UUID = Depends(require_admin_app),
    repository: WebhookAdminRepository = Depends(_require_repository),
):
    changes = {
        key: value
        for key, value in payload.model_dump(exclude_unset=True).items()
        if value is not None
    }
    if "url" in changes:
        await _ensure_public_destination(changes["url"])
    webhook = await repository.update_endpoint(app_id, webhook_id, changes)
    if webhook is None:
        _webhook_not_found()
    return webhook


@router.delete(
    "/webhooks/{webhook_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_webhook(
    webhook_id: UUID4,
    app_id: uuid.UUID = Depends(require_admin_app),
    repository: WebhookAdminRepository = Depends(_require_repository),
):
    deleted = await repository.delete_endpoint(app_id, webhook_id)
    if not deleted:
        _webhook_not_found()
    return None


@router.get(
    "/webhooks/{webhook_id}/deliveries",
    status_code=status.HTTP_200_OK,
    response_model=list[WebhookDeliveryResponse],
)
async def list_webhook_deliveries(
    webhook_id: UUID4,
    app_id: uuid.UUID = Depends(require_admin_app),
    repository: WebhookAdminRepository = Depends(_require_repository),
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=100),
):
    webhook = await repository.get_endpoint(app_id, webhook_id)
    if webhook is None:
        _webhook_not_found()
    return await repository.list_deliveries(
        app_id, webhook_id, skip=skip, limit=limit
    )
