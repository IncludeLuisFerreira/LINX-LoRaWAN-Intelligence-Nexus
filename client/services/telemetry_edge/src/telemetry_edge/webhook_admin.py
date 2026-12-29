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
from datetime import datetime, timedelta, timezone
from typing import Any, NoReturn, Protocol

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    Request,
    Response,
    status,
)
from linx_shared.core.uuid4 import UUID4
from linx_shared.models.webhook_endpoint import WebhookEndpoint
from linx_shared.security.egress import (
    OutboundURLError,
    resolve_outbound_target_async,
    validate_outbound_url,
)
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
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
    ReplayIdempotencyConflict,
    WebhookDeliveryModel,
    WebhookEndpointModel,
    _async_database_url,
    _to_endpoint,
    _to_record,
)
from telemetry_edge.webhook_queue import QueueEnvelope
from telemetry_edge.webhook_secrets import (
    SecretCipher,
    build_secret_cipher,
    generate_webhook_secret,
    rotation_expires_at,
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


class WebhookSecretRotated(WebhookEndpointResponse):
    secret: str
    previous_secret_expires_at: datetime | None = None


class WebhookReplayResponse(BaseModel):
    replay_id: UUID4
    delivery: WebhookDeliveryResponse
    idempotent_replay: bool = False


class SecretRotationConflict(Exception):
    """Já existe janela de rotação ativa (previous_secret não expirou)."""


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

    async def rotate_endpoint_secret(
        self,
        application_id: uuid.UUID,
        webhook_id: uuid.UUID,
        *,
        now: datetime,
        window_seconds: int,
    ) -> tuple[WebhookEndpoint, str] | None:
        """Gera novo segredo e move o atual para previous_secret."""

    async def get_delivery_by_id(
        self,
        application_id: uuid.UUID,
        webhook_id: uuid.UUID,
        delivery_id: int,
    ) -> DeliveryRecord | None:
        """Carrega uma entrega do webhook/app."""

    async def find_replay_by_idempotency_key(
        self,
        application_id: uuid.UUID,
        webhook_id: uuid.UUID,
        key: str,
    ) -> DeliveryRecord | None:
        """Busca replay já criado pela mesma chave idempotente."""

    async def count_replays_since(
        self, application_id: uuid.UUID, since: datetime
    ) -> int:
        """Conta replays criados recentemente para aplicar rate limit."""

    async def create_replay_delivery(
        self,
        *,
        original: DeliveryRecord,
        payload: dict[str, Any],
        idempotency_key: str | None,
    ) -> DeliveryRecord:
        """Cria uma nova entrega pending preservando a dead original."""

    async def delete_delivery(
        self,
        application_id: uuid.UUID,
        webhook_id: uuid.UUID,
        delivery_id: int,
    ) -> bool:
        """Remove uma entrega criada por compensação de replay."""


class SqlAlchemyWebhookAdminRepository:
    """Implementação SQLAlchemy async nas tabelas locais do tenant."""

    def __init__(
        self,
        database_url: str,
        *,
        cipher: SecretCipher | None = None,
        settings: Any | None = None,
    ) -> None:
        self._database_url = _async_database_url(database_url)
        self._cipher = cipher
        self._settings = settings
        self._engine: AsyncEngine | None = None
        self._sessions: async_sessionmaker | None = None

    def _get_cipher(self) -> SecretCipher:
        if self._cipher is None:
            self._cipher = build_secret_cipher(
                self._settings or config_module.settings
            )
        return self._cipher

    async def _endpoint_from_row(
        self,
        row: WebhookEndpointModel,
        session: Any,
        *,
        now: datetime | None = None,
    ) -> WebhookEndpoint:
        cipher = self._get_cipher()
        reference = now or datetime.now(timezone.utc)
        if (
            row.previous_secret is not None
            and row.previous_secret_expires_at is not None
            and row.previous_secret_expires_at <= reference
        ):
            row.previous_secret = None
            row.previous_secret_key_id = None
            row.previous_secret_version = None
            row.previous_secret_expires_at = None
            await session.commit()
        endpoint = _to_endpoint(row, cipher)
        if (
            cipher.is_legacy(row.secret)
            or row.secret.startswith(b"v1|")
            or row.secret_key_id is None
        ):
            version = int(row.secret_version or 1)
            encrypted = cipher.encrypt(
                bytes(endpoint.secret),
                app_id=str(row.application_id),
                webhook_id=str(row.id),
                version=version,
            )
            row.secret = encrypted.blob
            row.secret_key_id = encrypted.key_id
            row.secret_provider = encrypted.provider
            row.secret_version = version
            await session.commit()
        return endpoint

    async def connect(self) -> None:
        if self._engine is None:
            self._engine = create_async_engine(
                self._database_url, pool_pre_ping=True
            )
            self._sessions = async_sessionmaker(
                self._engine, expire_on_commit=False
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
        webhook_id = uuid.uuid4()
        encrypted = self._get_cipher().encrypt(
            secret,
            app_id=str(application_id),
            webhook_id=str(webhook_id),
            version=1,
        )
        row = WebhookEndpointModel(
            id=webhook_id,
            application_id=application_id,
            credential_id=None,
            url=url,
            secret=encrypted.blob,
            secret_key_id=encrypted.key_id,
            secret_provider=encrypted.provider,
            secret_version=encrypted.version,
            events=list(events),
            enabled=enabled,
            created_at=now,
            updated_at=now,
        )
        async with session_factory() as session:
            session.add(row)
            await session.commit()
            await session.refresh(row)
            return await self._endpoint_from_row(row, session, now=now)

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
            return [
                await self._endpoint_from_row(row, session)
                for row in result.all()
            ]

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
            if row is None:
                return None
            return await self._endpoint_from_row(row, session)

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
            return await self._endpoint_from_row(row, session)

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

    async def rotate_endpoint_secret(
        self,
        application_id: uuid.UUID,
        webhook_id: uuid.UUID,
        *,
        now: datetime,
        window_seconds: int,
    ) -> tuple[WebhookEndpoint, str] | None:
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
            if (
                row.previous_secret is not None
                and row.previous_secret_expires_at is not None
                and row.previous_secret_expires_at > now
            ):
                raise SecretRotationConflict(
                    "exist um secret anterior ainda na janela de rotação"
                )
            cipher = self._get_cipher()
            if (
                row.previous_secret is not None
                and row.previous_secret_expires_at is not None
                and row.previous_secret_expires_at <= now
            ):
                row.previous_secret = None
                row.previous_secret_key_id = None
                row.previous_secret_version = None
                row.previous_secret_expires_at = None
            new_version = int(row.secret_version or 1) + 1
            new_secret = generate_webhook_secret()
            encrypted = cipher.encrypt(
                new_secret.encode("utf-8"),
                app_id=str(application_id),
                webhook_id=str(webhook_id),
                version=new_version,
            )
            row.previous_secret = row.secret
            row.previous_secret_key_id = row.secret_key_id
            row.previous_secret_version = row.secret_version
            row.previous_secret_expires_at = rotation_expires_at(
                now, window_seconds
            )
            row.secret = encrypted.blob
            row.secret_key_id = encrypted.key_id
            row.secret_provider = encrypted.provider
            row.secret_version = new_version
            row.updated_at = now
            await session.commit()
            await session.refresh(row)
            endpoint = await self._endpoint_from_row(row, session, now=now)
            return endpoint, new_secret

    async def get_delivery_by_id(
        self,
        application_id: uuid.UUID,
        webhook_id: uuid.UUID,
        delivery_id: int,
    ) -> DeliveryRecord | None:
        session_factory = self._require_sessions()
        async with session_factory() as session:
            row = await session.get(WebhookDeliveryModel, delivery_id)
            if (
                row is None
                or row.application_id != application_id
                or row.webhook_id != webhook_id
            ):
                return None
            return _to_record(row)

    async def find_replay_by_idempotency_key(
        self,
        application_id: uuid.UUID,
        webhook_id: uuid.UUID,
        key: str,
    ) -> DeliveryRecord | None:
        session_factory = self._require_sessions()
        async with session_factory() as session:
            row = await session.scalar(
                select(WebhookDeliveryModel).where(
                    WebhookDeliveryModel.application_id == application_id,
                    WebhookDeliveryModel.webhook_id == webhook_id,
                    WebhookDeliveryModel.replay_idempotency_key == key,
                )
            )
            return _to_record(row) if row is not None else None

    async def count_replays_since(
        self, application_id: uuid.UUID, since: datetime
    ) -> int:
        from sqlalchemy import func

        session_factory = self._require_sessions()
        async with session_factory() as session:
            count = await session.scalar(
                select(func.count(WebhookDeliveryModel.id)).where(
                    WebhookDeliveryModel.application_id == application_id,
                    WebhookDeliveryModel.replay_id.is_not(None),
                    WebhookDeliveryModel.created_at >= since,
                )
            )
            return int(count or 0)

    async def create_replay_delivery(
        self,
        *,
        original: DeliveryRecord,
        payload: dict[str, Any],
        idempotency_key: str | None,
    ) -> DeliveryRecord:
        replay_id = uuid.uuid4()
        session_factory = self._require_sessions()
        async with session_factory() as session:
            row = WebhookDeliveryModel(
                webhook_id=original.webhook_id,
                application_id=original.application_id,
                event_id=original.event_id,
                event_type=original.event_type,
                status="pending",
                attempts=0,
                created_at=datetime.now(timezone.utc),
                payload=payload,
                replay_id=replay_id,
                replay_of_id=original.id,
                replay_idempotency_key=idempotency_key,
            )
            session.add(row)
            try:
                await session.commit()
            except IntegrityError:
                await session.rollback()
                if idempotency_key is None:
                    raise
                existing = await session.scalar(
                    select(WebhookDeliveryModel).where(
                        WebhookDeliveryModel.application_id
                        == original.application_id,
                        WebhookDeliveryModel.webhook_id == original.webhook_id,
                        WebhookDeliveryModel.replay_idempotency_key
                        == idempotency_key,
                    )
                )
                if existing is not None:
                    raise ReplayIdempotencyConflict(
                        _to_record(existing)
                    ) from None
                raise
            await session.refresh(row)
            return _to_record(row)

    async def delete_delivery(
        self,
        application_id: uuid.UUID,
        webhook_id: uuid.UUID,
        delivery_id: int,
    ) -> bool:
        session_factory = self._require_sessions()
        async with session_factory() as session:
            row = await session.get(WebhookDeliveryModel, delivery_id)
            if (
                row is None
                or row.application_id != application_id
                or row.webhook_id != webhook_id
            ):
                return False
            await session.delete(row)
            await session.commit()
            return True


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
    secret = generate_webhook_secret()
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


@router.post(
    "/webhooks/{webhook_id}/rotate-secret",
    status_code=status.HTTP_200_OK,
    response_model=WebhookSecretRotated,
)
async def rotate_webhook_secret(
    webhook_id: UUID4,
    response: Response,
    request: Request,
    app_id: uuid.UUID = Depends(require_admin_app),
    repository: WebhookAdminRepository = Depends(_require_repository),
):
    settings = _settings_for_request(request)
    now = datetime.now(timezone.utc)
    try:
        result = await repository.rotate_endpoint_secret(
            app_id,
            webhook_id,
            now=now,
            window_seconds=settings.webhook_secret_rotation_window_seconds,
        )
    except SecretRotationConflict as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc
    if result is None:
        _webhook_not_found()
    webhook, new_secret = result
    response.headers["Cache-Control"] = "no-store"
    return WebhookSecretRotated(
        **WebhookEndpointResponse.model_validate(webhook).model_dump(),
        secret=new_secret,
        previous_secret_expires_at=getattr(
            webhook, "previous_secret_expires_at", None
        ),
    )


@router.post(
    "/webhooks/{webhook_id}/deliveries/{delivery_id}/replay",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=WebhookReplayResponse,
)
async def replay_webhook_delivery(
    webhook_id: UUID4,
    delivery_id: int,
    request: Request,
    app_id: uuid.UUID = Depends(require_admin_app),
    repository: WebhookAdminRepository = Depends(_require_repository),
):
    settings = _settings_for_request(request)
    queue = getattr(request.app.state, "webhook_queue", None)
    if queue is None:
        fanout = getattr(request.app.state, "fanout", None)
        queue = getattr(fanout, "webhook_queue", None)
    if queue is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Webhook queue unavailable",
        )
    webhook = await repository.get_endpoint(app_id, webhook_id)
    if webhook is None:
        _webhook_not_found()
    original = await repository.get_delivery_by_id(
        app_id, webhook_id, delivery_id
    )
    if original is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Delivery not found!",
        )
    if original.status != "dead":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only dead deliveries can be replayed",
        )
    idempotency_key = (
        request.headers.get("Idempotency-Key") or ""
    ).strip() or None
    if idempotency_key:
        existing = await repository.find_replay_by_idempotency_key(
            app_id, webhook_id, idempotency_key
        )
        if existing is not None and existing.replay_id is not None:
            return WebhookReplayResponse(
                replay_id=existing.replay_id,
                delivery=WebhookDeliveryResponse.model_validate(existing),
                idempotent_replay=True,
            )
    now = datetime.now(timezone.utc)
    window_start = now - timedelta(
        seconds=settings.webhook_replay_window_seconds
    )
    recent = await repository.count_replays_since(app_id, window_start)
    if recent >= settings.webhook_replay_max_per_window:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Replay rate limit exceeded",
        )
    payload = dict(original.payload or {})
    payload["envelope_id"] = str(original.event_id)
    try:
        replay = await repository.create_replay_delivery(
            original=original,
            payload=payload,
            idempotency_key=idempotency_key,
        )
    except ReplayIdempotencyConflict as exc:
        existing = exc.existing
        assert existing.replay_id is not None
        return WebhookReplayResponse(
            replay_id=existing.replay_id,
            delivery=WebhookDeliveryResponse.model_validate(existing),
            idempotent_replay=True,
        )
    envelope = QueueEnvelope(
        delivery_id=str(uuid.uuid4()),
        event_id=str(original.event_id),
        app_id=str(app_id),
        enqueued_at=now.timestamp(),
        payload=payload,
        webhook_id=str(webhook_id),
    )
    try:
        await queue.enqueue(envelope)
    except Exception as exc:  # noqa: BLE001
        logger.error(
            "falha ao enfileirar replay webhook_id=%s delivery_id=%s erro=%s",
            webhook_id,
            replay.id,
            exc,
        )
        try:
            if replay.id is not None:
                await repository.delete_delivery(app_id, webhook_id, replay.id)
        except Exception as cleanup_exc:  # noqa: BLE001
            logger.error(
                "falha ao compensar replay delivery_id=%s erro=%s",
                replay.id,
                cleanup_exc,
            )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Webhook queue unavailable",
        ) from exc
    assert replay.replay_id is not None
    return WebhookReplayResponse(
        replay_id=replay.replay_id,
        delivery=WebhookDeliveryResponse.model_validate(replay),
    )


def _normalize_dlq_entry(
    entry: Any, webhook_id: uuid.UUID
) -> dict[str, Any] | None:
    """Normaliza shape e restringe DLQ ao webhook da app autenticada."""
    if not isinstance(entry, dict):
        return None
    inner = entry.get("entry")
    if isinstance(inner, dict):
        normalized = {
            **inner,
            **{key: value for key, value in entry.items() if key != "entry"},
        }
        owner = inner.get("webhook_id") or entry.get("webhook_id")
    else:
        normalized = dict(entry)
        owner = entry.get("webhook_id") or entry.get("endpoint_id")
    if owner is None or str(owner) != str(webhook_id):
        return None
    normalized["webhook_id"] = str(owner)
    return normalized


@router.get(
    "/webhooks/{webhook_id}/dlq",
    status_code=status.HTTP_200_OK,
)
async def list_webhook_dlq(
    webhook_id: UUID4,
    request: Request,
    app_id: uuid.UUID = Depends(require_admin_app),
    repository: WebhookAdminRepository = Depends(_require_repository),
):
    webhook = await repository.get_endpoint(app_id, webhook_id)
    if webhook is None:
        _webhook_not_found()
    queue = getattr(request.app.state, "webhook_queue", None)
    if queue is None:
        fanout = getattr(request.app.state, "fanout", None)
        queue = getattr(fanout, "webhook_queue", None)
    if queue is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Webhook queue unavailable",
        )
    entries = await queue.dlq_entries(str(app_id))
    normalized: list[dict[str, Any]] = []
    for entry in entries:
        item = _normalize_dlq_entry(entry, webhook_id)
        if item is not None:
            normalized.append(item)
    return normalized
