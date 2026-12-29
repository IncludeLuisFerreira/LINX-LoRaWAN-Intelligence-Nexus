"""Despacho assíncrono de webhooks com fila durável at-least-once (#448).

O fan-out publica cada evento em um canal SSE e em uma lista Redis por app
com envelope imutável. O worker reivindica itens com Lua atômico (fila →
processing + hash de lease), entrega aos endpoints e só dá ACK após concluir.
Crash entre claim e ack deixa o lease expirar; o reaper recoloca o item na
fila (duplicata at-least-once é esperada e o consumidor deduplica por
``X-Linx-Event-Id``). Leases renovadas nunca são removidas pelo reaper.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Protocol

from linx_shared.models.webhook_endpoint import WebhookEndpoint
from linx_shared.observability.emf import EmfEmitter
from linx_shared.observability.metrics import (
    METRIC_WEBHOOK_RETRY_SCHEDULED,
    SERVICE_TELEMETRY_EDGE,
)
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
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from telemetry_edge import config as config_module
from telemetry_edge.webhook_delivery import (
    DeliveryRecord,
    WebhookDeliveryService,
    endpoint_accepts,
)
from telemetry_edge.webhook_queue import (
    EVENT_NAMESPACE,
    RedisWebhookQueue,
    event_identity,
)
from telemetry_edge.webhook_retry import RetryEntry, RetryQueue
from telemetry_edge.webhook_secrets import (
    SecretCipher,
    build_secret_cipher,
)

logger = logging.getLogger(__name__)


class WebhookDispatchError(RuntimeError):
    """Algum endpoint elegível não foi entregue nem teve retry durável."""

    def __init__(self, failures: list[str]) -> None:
        self.failures = failures
        super().__init__(
            f"{len(failures)} endpoint(s) sem entrega/retry durável: "
            + "; ".join(failures)
        )


class ReplayIdempotencyConflict(Exception):
    """Replay concorrente com a mesma chave idempotente já persistido."""

    def __init__(self, existing: DeliveryRecord) -> None:
        self.existing = existing
        super().__init__("replay idempotente já existe")


WEBHOOK_QUEUE_PREFIX = "linx.telemetry.webhooks"
EVENT_NAMESPACE = EVENT_NAMESPACE


class _WebhookBase(DeclarativeBase):
    """Base local do schema de webhooks no banco do tenant."""


class WebhookEndpointModel(_WebhookBase):
    __tablename__ = "webhook_endpoints"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    application_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), nullable=False
    )
    credential_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True
    )
    url: Mapped[str] = mapped_column(Text, nullable=False)
    secret: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    secret_key_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    secret_provider: Mapped[str | None] = mapped_column(Text, nullable=True)
    secret_version: Mapped[int] = mapped_column(
        Integer, default=1, nullable=False
    )
    previous_secret: Mapped[bytes | None] = mapped_column(
        LargeBinary, nullable=True
    )
    previous_secret_key_id: Mapped[str | None] = mapped_column(
        Text, nullable=True
    )
    previous_secret_version: Mapped[int | None] = mapped_column(
        Integer, nullable=True
    )
    previous_secret_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    events: Mapped[list[str]] = mapped_column(
        JSONB, default=lambda: ["up"], nullable=False
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, nullable=False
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
        BigInteger, primary_key=True, autoincrement=True
    )
    webhook_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), nullable=False
    )
    application_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), nullable=False
    )
    event_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), nullable=False
    )
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    attempts: Mapped[int] = mapped_column(
        SmallInteger, default=0, nullable=False
    )
    last_status_code: Mapped[int | None] = mapped_column(
        Integer, nullable=True
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    next_attempt_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    payload: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB, nullable=True
    )
    replay_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True
    )
    replay_of_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    replay_idempotency_key: Mapped[str | None] = mapped_column(
        Text, nullable=True
    )

    __table_args__ = (
        Index(
            "ix_webhook_deliveries_webhook_created",
            "webhook_id",
            "created_at",
        ),
    )


def _async_database_url(database_url: str) -> str:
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


def app_id_from_queue(queue_key: str) -> str:
    prefix = f"{WEBHOOK_QUEUE_PREFIX}."
    if not queue_key.startswith(prefix):
        raise ValueError(f"fila de webhook inválida: {queue_key!r}")
    rest = queue_key.removeprefix(prefix)
    return rest.split(":", 1)[0]


class EndpointRepository(Protocol):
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
        emitter: EmfEmitter | None = None,
    ) -> None:
        self._endpoints = endpoints
        self._delivery = delivery
        self._retry_queue = retry_queue
        self._emitter = emitter or EmfEmitter(SERVICE_TELEMETRY_EDGE)

    async def dispatch(
        self,
        app_id: str,
        event: dict[str, Any],
        *,
        target_webhook_id: uuid.UUID | str | None = None,
    ) -> int:
        try:
            application_id = uuid.UUID(str(app_id))
        except (TypeError, ValueError):
            logger.warning("app_id inválido no fan-out: %r", app_id)
            return 0
        event_type = str(event.get("event_type") or "").strip()
        if not event_type:
            logger.warning(
                "evento sem event_type descartado app_id=%s", app_id
            )
            return 0
        event_id = event_identity(str(application_id), event)
        endpoints = await self._endpoints.list_enabled(application_id)
        target = (
            uuid.UUID(str(target_webhook_id))
            if target_webhook_id is not None
            else None
        )
        delivered = 0
        failures: list[str] = []
        for endpoint in endpoints:
            if endpoint.application_id != application_id:
                logger.warning(
                    "endpoint de outra aplicação ignorado webhook_id=%s",
                    endpoint.id,
                )
                continue
            if target is not None and endpoint.id != target:
                continue
            if not endpoint_accepts(endpoint, event_type):
                continue
            try:
                record = await self._delivery.deliver(
                    endpoint, event_id, event_type, event
                )
                if record is None:
                    # Endpoint desabilitado/desinscrito concorrentemente:
                    # nada a entregar nem retry pendente.
                    continue
                status = getattr(record, "status", None)
                if (
                    status == "failed"
                    and getattr(record, "next_attempt_at", None) is not None
                ):
                    await self._schedule_retry(
                        endpoint, event_id, event_type, event, record
                    )
                elif status == "dead":
                    await self._dead_letter(
                        endpoint, event_id, event_type, event, record
                    )
            except Exception as exc:  # noqa: BLE001
                logger.error(
                    "falha ao entregar/agendar webhook webhook_id=%s "
                    "event_id=%s erro=%s",
                    endpoint.id,
                    event_id,
                    exc,
                )
                failures.append(f"{endpoint.id}: {exc}")
                continue
            delivered += 1
        if failures:
            raise WebhookDispatchError(failures)
        return delivered

    async def _schedule_retry(
        self,
        endpoint: WebhookEndpoint,
        event_id: uuid.UUID,
        event_type: str,
        payload: dict[str, Any],
        record: DeliveryRecord,
    ) -> None:
        if record.next_attempt_at is None:
            return
        if self._retry_queue is None:
            raise RuntimeError(
                "fila de retry indisponível para persistir entrega failed"
            )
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
        self._emitter.with_context(
            app_id=str(endpoint.application_id)
        ).emit_metric(METRIC_WEBHOOK_RETRY_SCHEDULED, 1, "Count")

    async def _dead_letter(
        self,
        endpoint: WebhookEndpoint,
        event_id: uuid.UUID,
        event_type: str,
        payload: dict[str, Any],
        record: DeliveryRecord,
    ) -> None:
        if self._retry_queue is None:
            raise RuntimeError(
                "fila de retry/DLQ indisponível para entrega dead"
            )
        push = getattr(self._retry_queue, "push_dlq", None)
        if push is None:
            return
        await push(
            str(endpoint.application_id),
            RetryEntry.from_delivery(
                endpoint,
                event_id,
                event_type,
                payload,
                datetime.now(timezone.utc),
                attempts=record.attempts,
            ),
            "permanent_failure",
        )


class WebhookWorker:
    """Loop consumidor da fila durável; ack só após dispatch concluído."""

    def __init__(
        self,
        fanout: Any,
        dispatcher: WebhookDispatcher,
        *,
        queue: RedisWebhookQueue | None = None,
        app_id: str | None = None,
        consumer_id: str | None = None,
        batch_size: int = 50,
        poll_interval: float = 1.0,
        lease_extend_interval: float | None = None,
    ) -> None:
        self._fanout = fanout
        self._dispatcher = dispatcher
        self._queue = queue
        if self._queue is None and hasattr(fanout, "webhook_queue"):
            self._queue = fanout.webhook_queue
        self._app_id = app_id or getattr(fanout, "app_id", None)
        self._consumer_id = consumer_id or str(uuid.uuid4())
        self._batch_size = max(batch_size, 1)
        self._poll_interval = max(poll_interval, 0.05)
        self._lease_extend_interval = lease_extend_interval

    @property
    def consumer_id(self) -> str:
        return self._consumer_id

    async def _extend_loop(
        self, app_id: str, delivery_id: str, token: str, stop: asyncio.Event
    ) -> None:
        queue = self._queue
        if queue is None:
            return
        interval = self._lease_extend_interval
        if interval is None:
            interval = max(
                float(getattr(queue, "_lease_ttl", 30.0)) / 3.0, 0.05
            )
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), timeout=interval)
                return
            except asyncio.TimeoutError:
                pass
            try:
                ok = await queue.extend_lease(app_id, delivery_id, token)
                if not ok:
                    logger.warning(
                        "lease perdido durante entrega delivery_id=%s",
                        delivery_id,
                    )
                    return
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "falha ao renovar lease delivery_id=%s erro=%s",
                    delivery_id,
                    exc,
                )

    async def _claim_loop(self, app_id: str, queue: RedisWebhookQueue) -> int:
        processed = 0
        await queue.register_consumer(app_id, self._consumer_id)
        for _ in range(self._batch_size):
            token = str(uuid.uuid4())
            envelope = await queue.claim(app_id, self._consumer_id, token)
            if envelope is None:
                break
            if envelope.app_id != app_id:
                logger.warning(
                    "envelope de app divergente descartado app_id=%s",
                    app_id,
                )
                await queue.ack(
                    app_id, self._consumer_id, envelope.delivery_id, token
                )
                continue
            stop = asyncio.Event()
            extender = asyncio.create_task(
                self._extend_loop(app_id, envelope.delivery_id, token, stop)
            )
            try:
                target = (
                    uuid.UUID(envelope.webhook_id)
                    if envelope.webhook_id
                    else None
                )
                await self._dispatcher.dispatch(
                    app_id, envelope.payload, target_webhook_id=target
                )
            except Exception as exc:  # noqa: BLE001
                # Sem ack: lease expira e o reaper reentrega (at-least-once).
                logger.error(
                    "falha ao despachar webhook app_id=%s delivery_id=%s "
                    "erro=%s",
                    app_id,
                    envelope.delivery_id,
                    exc,
                )
                stop.set()
                await extender
                continue
            stop.set()
            await extender
            acked = await queue.ack(
                app_id, self._consumer_id, envelope.delivery_id, token
            )
            if not acked:
                logger.warning(
                    "ack de webhook rejeitado (lease expirado/perdido) "
                    "delivery_id=%s",
                    envelope.delivery_id,
                )
            processed += 1
        return processed

    async def _legacy_loop(self) -> int:
        processed = 0
        fanout = self._fanout
        async for queue_key in fanout.client.scan_iter(
            match=f"{WEBHOOK_QUEUE_PREFIX}.*", count=100
        ):
            try:
                app_id = app_id_from_queue(queue_key)
            except ValueError as exc:
                logger.warning("%s", exc)
                continue
            for _ in range(self._batch_size):
                event = await fanout.dequeue_webhook(app_id)
                if event is None:
                    break
                try:
                    await self._dispatcher.dispatch(app_id, event)
                except Exception as exc:  # noqa: BLE001
                    logger.error(
                        "falha ao despachar webhook app_id=%s erro=%s",
                        app_id,
                        exc,
                    )
                    continue
                processed += 1
        return processed

    async def run_once(self) -> int:
        if self._queue is not None and self._app_id:
            total = 0
            total += await self._claim_loop(str(self._app_id), self._queue)
            await self._queue.reap_all(str(self._app_id))
            return total
        return await self._legacy_loop()

    async def run(self, stop_event: asyncio.Event | None = None) -> None:
        stop = stop_event or asyncio.Event()
        if self._queue is not None and self._app_id:
            await self._queue.register_consumer(
                str(self._app_id), self._consumer_id
            )
        heartbeat_task: asyncio.Task | None = None
        if self._queue is not None and self._app_id:
            queue = self._queue
            app_id = str(self._app_id)

            async def _hb() -> None:
                interval = max(
                    float(getattr(queue, "_consumer_ttl", 30.0)) / 3.0,
                    0.05,
                )
                while not stop.is_set():
                    try:
                        await asyncio.wait_for(stop.wait(), timeout=interval)
                        return
                    except asyncio.TimeoutError:
                        pass
                    try:
                        await queue.register_consumer(
                            app_id, self._consumer_id
                        )
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("heartbeat de consumer falhou: %s", exc)

            heartbeat_task = asyncio.create_task(_hb())
        try:
            while not stop.is_set():
                try:
                    processed = await self.run_once()
                except Exception as exc:  # noqa: BLE001
                    logger.error("worker de webhooks falhou: %s", exc)
                    processed = 0
                if processed == 0:
                    try:
                        await asyncio.wait_for(
                            stop.wait(), timeout=self._poll_interval
                        )
                    except asyncio.TimeoutError:
                        continue
        finally:
            if heartbeat_task is not None:
                heartbeat_task.cancel()
                await asyncio.gather(heartbeat_task, return_exceptions=True)
            if self._queue is not None and self._app_id:
                try:
                    await self._queue.reap_all(str(self._app_id))
                    await self._queue.unregister_consumer(
                        str(self._app_id), self._consumer_id
                    )
                except Exception:  # noqa: BLE001
                    pass


class WebhookReaper:
    """Loop periódico de reaper/GC por app."""

    def __init__(
        self,
        queue: RedisWebhookQueue,
        app_id: str,
        *,
        poll_interval: float = 1.0,
    ) -> None:
        self._queue = queue
        self._app_id = str(app_id)
        self._poll_interval = max(poll_interval, 0.05)

    async def run_once(self) -> tuple[int, int]:
        return await self._queue.reap_all(self._app_id)

    async def run(self, stop_event: asyncio.Event | None = None) -> None:
        stop = stop_event or asyncio.Event()
        while not stop.is_set():
            try:
                await self.run_once()
            except Exception as exc:  # noqa: BLE001
                logger.error("reaper de webhooks falhou: %s", exc)
            try:
                await asyncio.wait_for(
                    stop.wait(), timeout=self._poll_interval
                )
            except asyncio.TimeoutError:
                continue


def _to_endpoint(
    row: WebhookEndpointModel, cipher: SecretCipher | None = None
) -> WebhookEndpoint:
    secret = row.secret
    previous = row.previous_secret
    if cipher is not None:
        secret = cipher.decrypt(
            row.secret,
            app_id=str(row.application_id),
            webhook_id=str(row.id),
            version=int(row.secret_version or 1),
        )
        if row.previous_secret is not None:
            previous = cipher.decrypt(
                row.previous_secret,
                app_id=str(row.application_id),
                webhook_id=str(row.id),
                version=int(
                    row.previous_secret_version or row.secret_version or 1
                ),
            )
    endpoint = WebhookEndpoint(
        id=row.id,
        application_id=row.application_id,
        credential_id=row.credential_id,
        url=row.url,
        secret=secret,
        events=list(row.events or []),
        enabled=row.enabled,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )
    endpoint.secret_key_id = row.secret_key_id or "default"
    endpoint.secret_provider = row.secret_provider
    endpoint.secret_version = row.secret_version or 1
    endpoint.previous_secret = previous
    endpoint.previous_secret_expires_at = row.previous_secret_expires_at
    return endpoint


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
        payload=orm.payload,
        replay_id=orm.replay_id,
        replay_of_id=orm.replay_of_id,
        replay_idempotency_key=orm.replay_idempotency_key,
    )


class SqlAlchemyWebhookRepository:
    """Endpoints e entregas no TimescaleDB local do tenant."""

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
                "SqlAlchemyWebhookRepository.connect() não foi chamado"
            )
        return self._sessions

    async def _decrypt_row(
        self, row: WebhookEndpointModel, session: Any
    ) -> WebhookEndpoint:
        cipher = self._get_cipher()
        endpoint = _to_endpoint(row, cipher)
        if (
            cipher.is_legacy(row.secret)
            or (row.secret.startswith(b"v1|"))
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
            return [
                await self._decrypt_row(row, session) for row in result.all()
            ]

    async def get(self, webhook_id: uuid.UUID) -> WebhookEndpoint | None:
        session_factory = self._require_sessions()
        async with session_factory() as session:
            row = await session.get(WebhookEndpointModel, webhook_id)
            if row is None:
                return None
            return await self._decrypt_row(row, session)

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
                .order_by(
                    WebhookDeliveryModel.created_at.desc(),
                    WebhookDeliveryModel.id.desc(),
                )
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
                    payload=record.payload,
                    replay_id=record.replay_id,
                    replay_of_id=record.replay_of_id,
                    replay_idempotency_key=record.replay_idempotency_key,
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
                if record.payload is not None:
                    row.payload = record.payload
            await session.commit()
            await session.refresh(row)
            return _to_record(row)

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
        record = DeliveryRecord(
            id=None,
            webhook_id=original.webhook_id,
            application_id=original.application_id,
            event_id=original.event_id,
            event_type=original.event_type,
            status="pending",
            attempts=0,
            payload=payload,
            created_at=datetime.now(timezone.utc),
            replay_id=replay_id,
            replay_of_id=original.id,
            replay_idempotency_key=idempotency_key,
        )
        try:
            return await self.save(record)
        except IntegrityError:
            if idempotency_key is None:
                raise
            existing = await self.find_replay_by_idempotency_key(
                original.application_id,
                original.webhook_id,
                idempotency_key,
            )
            if existing is not None:
                raise ReplayIdempotencyConflict(existing) from None
            raise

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
