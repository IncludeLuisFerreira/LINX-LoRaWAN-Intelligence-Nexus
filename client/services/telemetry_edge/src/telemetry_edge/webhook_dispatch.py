"""Despacho assíncrono de eventos para endpoints de webhook do tenant.

O fan-out publica cada evento em um canal SSE e em uma lista Redis por
aplicação. Este módulo consome essas listas com um worker dedicado:

1. descobre as apps com fila pendente via ``SCAN``;
2. retira eventos com ``LPOP`` (uma vez por evento);
3. consulta no TimescaleDB local do tenant os endpoints habilitados da app;
4. aplica o filtro ``events`` e delega a entrega assinada ao serviço de
   entrega.

A falha de um endpoint/evento é isolada: o worker registra e segue para o
próximo. Nenhuma exceção de entrega chega ao consumidor do tenant nem ao SSE.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Protocol

from linx_shared.models.webhook_endpoint import WebhookEndpoint
from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Index,
    Integer,
    LargeBinary,
    SmallInteger,
    String,
    Text,
    select,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from telemetry_edge.webhook_delivery import (
    DeliveryRecord,
    WebhookDeliveryService,
    endpoint_accepts,
)
from telemetry_edge.webhook_retry import RetryEntry, RetryQueue

logger = logging.getLogger(__name__)

WEBHOOK_QUEUE_PREFIX = "linx.telemetry.webhooks"
EVENT_NAMESPACE = uuid.UUID("1b2c3d4e-5f60-4718-9a2b-3c4d5e6f7081")


class _WebhookBase(DeclarativeBase):
    """Base local do schema de webhooks no banco do tenant.

    As tabelas usam UUIDs soltos (sem FKs para o plano de controle), então o
    mapeamento ORM local não referencia ``application`` nem
    ``api_credentials``.
    """


class WebhookEndpointModel(_WebhookBase):
    __tablename__ = "webhook_endpoints"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    application_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        nullable=False,
    )
    credential_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        nullable=True,
    )
    url: Mapped[str] = mapped_column(Text, nullable=False)
    secret: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    events: Mapped[list[str]] = mapped_column(
        JSONB,
        default=lambda: ["up"],
        nullable=False,
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean,
        default=True,
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    __table_args__ = (
        Index(
            "ix_webhook_endpoints_application_enabled",
            "application_id",
            "enabled",
        ),
    )


class WebhookDeliveryModel(_WebhookBase):
    __tablename__ = "webhook_deliveries"

    id: Mapped[int] = mapped_column(
        BigInteger,
        primary_key=True,
        autoincrement=True,
    )
    webhook_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        nullable=False,
    )
    application_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        nullable=False,
    )
    event_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        nullable=False,
    )
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    attempts: Mapped[int] = mapped_column(
        SmallInteger,
        default=0,
        nullable=False,
    )
    last_status_code: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    next_attempt_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    __table_args__ = (
        Index(
            "ix_webhook_deliveries_webhook_created",
            "webhook_id",
            "created_at",
        ),
    )


def _async_database_url(database_url: str) -> str:
    """Converte o DSN local ``postgresql://`` para o driver asyncpg."""
    cleaned = (database_url or "").strip()
    if not cleaned:
        raise ValueError("DSN do banco de webhooks é obrigatório")
    if "://" not in cleaned:
        return cleaned
    scheme, rest = cleaned.split("://", 1)
    if scheme in (
        "postgresql",
        "postgres",
        "postgresql+psycopg",
        "postgresql+psycopg2",
    ):
        return f"postgresql+asyncpg://{rest}"
    return cleaned


def event_identity(app_id: str, event: dict[str, Any]) -> uuid.UUID:
    """Id idempotente do evento, preferindo o ``envelope_id`` da origem."""
    raw = event.get("envelope_id") or event.get("event_id")
    if raw:
        try:
            return uuid.UUID(str(raw))
        except (TypeError, ValueError):
            logger.warning("envelope_id inválido descartado: %r", raw)
    basis = "|".join(
        [
            app_id,
            str(event.get("dev_eui", "")),
            str(event.get("timestamp", "")),
            str(event.get("event_type", "")),
        ]
    )
    return uuid.uuid5(EVENT_NAMESPACE, basis)


def app_id_from_queue(queue_key: str) -> str:
    prefix = f"{WEBHOOK_QUEUE_PREFIX}."
    if not queue_key.startswith(prefix):
        raise ValueError(f"fila de webhook inválida: {queue_key!r}")
    return queue_key.removeprefix(prefix)


class EndpointRepository(Protocol):
    """Consulta de endpoints ativos no banco do tenant."""

    async def list_enabled(
        self, application_id: uuid.UUID
    ) -> list[WebhookEndpoint]:
        """Retorna endpoints habilitados da aplicação."""


class WebhookDispatcher:
    """Seleciona endpoints de uma app e dispara as entregas do evento."""

    def __init__(
        self,
        endpoints: EndpointRepository,
        delivery: WebhookDeliveryService,
        retry_queue: RetryQueue | None = None,
    ) -> None:
        self._endpoints = endpoints
        self._delivery = delivery
        self._retry_queue = retry_queue

    async def dispatch(
        self,
        app_id: str,
        event: dict[str, Any],
    ) -> int:
        """Entrega o evento aos endpoints elegíveis; retorna quantos tentou."""
        try:
            application_id = uuid.UUID(str(app_id))
        except (TypeError, ValueError):
            logger.warning(
                "app_id inválido no fan-out de webhooks: %r", app_id
            )
            return 0

        event_type = str(event.get("event_type") or "").strip()
        if not event_type:
            logger.warning(
                "evento sem event_type descartado app_id=%s", app_id
            )
            return 0

        event_id = event_identity(str(application_id), event)
        endpoints = await self._endpoints.list_enabled(application_id)
        delivered = 0
        for endpoint in endpoints:
            # Defesa em profundidade: o repositório já filtra por app, mas um
            # endpoint de outra app nunca pode receber o evento.
            if endpoint.application_id != application_id:
                logger.warning(
                    "endpoint de outra aplicação ignorado webhook_id=%s",
                    endpoint.id,
                )
                continue
            if not endpoint_accepts(endpoint, event_type):
                continue
            try:
                record = await self._delivery.deliver(
                    endpoint,
                    event_id,
                    event_type,
                    event,
                )
            except Exception as exc:  # noqa: BLE001
                logger.error(
                    "falha isolada ao entregar webhook webhook_id=%s "
                    "event_id=%s erro=%s",
                    endpoint.id,
                    event_id,
                    exc,
                )
                continue
            if (
                record is not None
                and getattr(record, "status", None) == "failed"
                and getattr(record, "next_attempt_at", None) is not None
            ):
                await self._schedule_retry(
                    endpoint,
                    event_id,
                    event_type,
                    event,
                    record,
                )
            delivered += 1
        return delivered

    async def _schedule_retry(
        self,
        endpoint: WebhookEndpoint,
        event_id: uuid.UUID,
        event_type: str,
        payload: dict[str, Any],
        record: DeliveryRecord,
    ) -> None:
        """Agenda o retry sem que uma falha da fila quebre o despacho."""
        if self._retry_queue is None or record.next_attempt_at is None:
            return
        try:
            await self._retry_queue.schedule(
                RetryEntry.from_delivery(
                    endpoint,
                    event_id,
                    event_type,
                    payload,
                    record.next_attempt_at,
                    attempts=record.attempts,
                )
            )
        except Exception as exc:  # noqa: BLE001
            logger.error(
                "não foi possível agendar retry webhook_id=%s event_id=%s "
                "erro=%s",
                endpoint.id,
                event_id,
                exc,
            )


class WebhookWorker:
    """Loop consumidor das listas Redis de webhook do fan-out."""

    def __init__(
        self,
        fanout: Any,
        dispatcher: WebhookDispatcher,
        *,
        batch_size: int = 50,
        poll_interval: float = 1.0,
    ) -> None:
        self._fanout = fanout
        self._dispatcher = dispatcher
        self._batch_size = max(batch_size, 1)
        self._poll_interval = max(poll_interval, 0.05)

    async def run_once(self) -> int:
        """Drena até ``batch_size`` eventos de cada fila pendente."""
        processed = 0
        async for queue_key in self._fanout.client.scan_iter(
            match=f"{WEBHOOK_QUEUE_PREFIX}.*",
            count=100,
        ):
            try:
                app_id = app_id_from_queue(queue_key)
            except ValueError as exc:
                logger.warning("%s", exc)
                continue
            for _ in range(self._batch_size):
                event = await self._fanout.dequeue_webhook(app_id)
                if event is None:
                    break
                try:
                    await self._dispatcher.dispatch(app_id, event)
                except Exception as exc:  # noqa: BLE001
                    logger.error(
                        "falha ao despachar evento de webhook app_id=%s "
                        "erro=%s",
                        app_id,
                        exc,
                    )
                    continue
                processed += 1
        return processed

    async def run(self, stop_event: asyncio.Event | None = None) -> None:
        """Loop contínuo com backoff de polling e isolamento de falhas."""
        stop = stop_event or asyncio.Event()
        while not stop.is_set():
            try:
                processed = await self.run_once()
            except Exception as exc:  # noqa: BLE001
                logger.error("worker de webhooks falhou: %s", exc)
                processed = 0
            if processed == 0:
                try:
                    await asyncio.wait_for(
                        stop.wait(),
                        timeout=self._poll_interval,
                    )
                except asyncio.TimeoutError:
                    continue


def _to_endpoint(row: WebhookEndpointModel) -> WebhookEndpoint:
    return WebhookEndpoint(
        id=row.id,
        application_id=row.application_id,
        credential_id=row.credential_id,
        url=row.url,
        secret=row.secret,
        events=list(row.events or []),
        enabled=row.enabled,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _to_record(orm: WebhookDeliveryModel) -> DeliveryRecord:
    return DeliveryRecord(
        id=orm.id,
        webhook_id=orm.webhook_id,
        application_id=orm.application_id,
        event_id=orm.event_id,
        event_type=orm.event_type,
        status=orm.status,
        attempts=orm.attempts,
        last_status_code=orm.last_status_code,
        last_error=orm.last_error,
        next_attempt_at=orm.next_attempt_at,
        completed_at=orm.completed_at,
        created_at=orm.created_at,
    )


class SqlAlchemyWebhookRepository:
    """Endpoints e entregas no TimescaleDB local do tenant."""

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
                "SqlAlchemyWebhookRepository.connect() não foi chamado"
            )
        return self._sessions

    async def list_enabled(
        self, application_id: uuid.UUID
    ) -> list[WebhookEndpoint]:
        session_factory = self._require_sessions()
        async with session_factory() as session:
            result = await session.scalars(
                select(WebhookEndpointModel).where(
                    WebhookEndpointModel.application_id == application_id,
                    WebhookEndpointModel.enabled.is_(True),
                )
            )
            return [_to_endpoint(row) for row in result.all()]

    async def get(self, webhook_id: uuid.UUID) -> WebhookEndpoint | None:
        """Carrega um endpoint por id para o executor de retries."""
        session_factory = self._require_sessions()
        async with session_factory() as session:
            row = await session.get(WebhookEndpointModel, webhook_id)
            return _to_endpoint(row) if row is not None else None

    async def find(
        self, webhook_id: uuid.UUID, event_id: uuid.UUID
    ) -> DeliveryRecord | None:
        session_factory = self._require_sessions()
        async with session_factory() as session:
            row = await session.scalar(
                select(WebhookDeliveryModel)
                .where(
                    WebhookDeliveryModel.webhook_id == webhook_id,
                    WebhookDeliveryModel.event_id == event_id,
                )
                .order_by(WebhookDeliveryModel.created_at.desc())
                .limit(1)
            )
            return _to_record(row) if row is not None else None

    async def save(self, record: DeliveryRecord) -> DeliveryRecord:
        session_factory = self._require_sessions()
        async with session_factory() as session:
            if record.id is None:
                row = WebhookDeliveryModel(
                    webhook_id=record.webhook_id,
                    application_id=record.application_id,
                    event_id=record.event_id,
                    event_type=record.event_type,
                    status=record.status,
                    attempts=record.attempts,
                    last_status_code=record.last_status_code,
                    last_error=record.last_error,
                    next_attempt_at=record.next_attempt_at,
                    created_at=record.created_at or datetime.now(timezone.utc),
                    completed_at=record.completed_at,
                )
                session.add(row)
            else:
                row = await session.get(WebhookDeliveryModel, record.id)
                if row is None:
                    raise LookupError(
                        f"webhook_delivery {record.id} não encontrada"
                    )
                row.status = record.status
                row.attempts = record.attempts
                row.last_status_code = record.last_status_code
                row.last_error = record.last_error
                row.next_attempt_at = record.next_attempt_at
                row.completed_at = record.completed_at
            await session.commit()
            await session.refresh(row)
            return _to_record(row)
