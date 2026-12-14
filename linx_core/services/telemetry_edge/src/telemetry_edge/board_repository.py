"""Persistência de integrações e entregas de board no Postgres principal."""

from __future__ import annotations

import json
import logging
import uuid
from typing import Protocol

from linx_shared.models.board_delivery import BoardDelivery
from linx_shared.models.board_integration import BoardIntegration
from linx_shared.security.secrets import (
    decrypt_secret,
    load_secret_encryption_key,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    async_sessionmaker,
    create_async_engine,
)

from telemetry_edge.board_delivery import BoardDeliveryRecord
from telemetry_edge.boards.base import BoardIntegrationRuntime

logger = logging.getLogger(__name__)


class BoardIntegrationRepository(Protocol):
    async def list_enabled(
        self, application_id: uuid.UUID
    ) -> list[BoardIntegrationRuntime]:
        """Integrações habilitadas da aplicação, com credenciais decifradas."""

    async def get(
        self, integration_id: uuid.UUID
    ) -> BoardIntegrationRuntime | None:
        """Integração por id."""


class BoardDeliveryRepository(Protocol):
    async def find(
        self, integration_id: uuid.UUID, event_id: uuid.UUID
    ) -> BoardDeliveryRecord | None:
        """Entrega existente para idempotência."""

    async def save(self, record: BoardDeliveryRecord) -> BoardDeliveryRecord:
        """Insere ou atualiza a entrega."""


def _to_record(orm: BoardDelivery) -> BoardDeliveryRecord:
    return BoardDeliveryRecord(
        id=orm.id,
        integration_id=orm.integration_id,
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


def _decrypt_credentials(orm: BoardIntegration, key: bytes | None) -> dict:
    blob = orm.credentials_encrypted
    if not blob or key is None:
        return {}
    try:
        data = json.loads(decrypt_secret(blob.decode("utf-8"), key))
        tokens = data.get("device_tokens") or {}
        return {"device_tokens": {str(k): str(v) for k, v in tokens.items()}}
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
        logger.warning(
            "board.credentials_undecryptable integration_id=%s", orm.id
        )
        return {"device_tokens": {}}


def _to_runtime(
    orm: BoardIntegration, key: bytes | None
) -> BoardIntegrationRuntime:
    return BoardIntegrationRuntime(
        id=orm.id,
        application_id=orm.application_id,
        kind=orm.kind,
        config=dict(orm.config or {}),
        credentials=_decrypt_credentials(orm, key),
        enabled=orm.enabled,
    )


class SqlAlchemyBoardRepository:
    """Repositórios de board no engine do Postgres principal."""

    def __init__(self, database_url: str, *, encryption_key: str = "") -> None:
        if not (database_url or "").strip():
            raise ValueError("WEBHOOK_DB_URL é obrigatório")
        self._database_url = database_url
        self._encryption_key = encryption_key
        self._key: bytes | None = None
        self._key_loaded = False
        self._engine: AsyncEngine | None = None
        self._sessions: async_sessionmaker | None = None

    def _load_key(self) -> bytes | None:
        if not self._key_loaded:
            self._key_loaded = True
            if not self._encryption_key:
                logger.error("board.encryption_key_missing")
                return None
            try:
                self._key = load_secret_encryption_key(self._encryption_key)
            except ValueError as exc:
                logger.error("board.encryption_key_invalid erro=%s", exc)
        return self._key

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
                "SqlAlchemyBoardRepository.connect() não foi chamado"
            )
        return self._sessions

    async def list_enabled(
        self, application_id: uuid.UUID
    ) -> list[BoardIntegrationRuntime]:
        session_factory = self._require_sessions()
        async with session_factory() as session:
            rows = await session.scalars(
                select(BoardIntegration).where(
                    BoardIntegration.application_id == application_id,
                    BoardIntegration.enabled.is_(True),
                )
            )
            key = self._load_key()
            return [_to_runtime(row, key) for row in rows.all()]

    async def get(
        self, integration_id: uuid.UUID
    ) -> BoardIntegrationRuntime | None:
        session_factory = self._require_sessions()
        async with session_factory() as session:
            row = await session.get(BoardIntegration, integration_id)
            if row is None:
                return None
            return _to_runtime(row, self._load_key())

    async def find(
        self, integration_id: uuid.UUID, event_id: uuid.UUID
    ) -> BoardDeliveryRecord | None:
        session_factory = self._require_sessions()
        async with session_factory() as session:
            row = await session.scalar(
                select(BoardDelivery)
                .where(
                    BoardDelivery.integration_id == integration_id,
                    BoardDelivery.event_id == event_id,
                )
                .order_by(BoardDelivery.created_at.desc())
                .limit(1)
            )
            return _to_record(row) if row is not None else None

    async def save(self, record: BoardDeliveryRecord) -> BoardDeliveryRecord:
        session_factory = self._require_sessions()
        async with session_factory() as session:
            if record.id is None:
                row = BoardDelivery(
                    integration_id=record.integration_id,
                    application_id=record.application_id,
                    event_id=record.event_id,
                    event_type=record.event_type,
                    status=record.status,
                    attempts=record.attempts,
                    last_status_code=record.last_status_code,
                    last_error=record.last_error,
                    next_attempt_at=record.next_attempt_at,
                    created_at=record.created_at,
                    completed_at=record.completed_at,
                )
                session.add(row)
            else:
                row = await session.get(BoardDelivery, record.id)
                if row is None:
                    raise LookupError(
                        f"board_delivery {record.id} não encontrada"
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
