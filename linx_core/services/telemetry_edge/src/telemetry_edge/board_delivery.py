"""Estado de entrega das integrações de board (Postgres principal)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from telemetry_edge.boards.base import BoardSendResult
from telemetry_edge.webhook_delivery import (
    BACKOFF_SCHEDULE,
    MAX_ATTEMPTS,
    utcnow,
)


@dataclass
class BoardDeliveryRecord:
    """Estado de uma entrega, independente do ORM."""

    id: int | None
    integration_id: uuid.UUID
    application_id: uuid.UUID
    event_id: uuid.UUID
    event_type: str
    status: str = "pending"
    attempts: int = 0
    last_status_code: int | None = None
    last_error: str | None = None
    next_attempt_at: datetime | None = None
    completed_at: datetime | None = None
    created_at: datetime | None = None


class BoardDeliveryService:
    """Abre e finaliza registros de entrega com idempotência."""

    def __init__(
        self,
        repository,
        *,
        backoff: tuple[int, ...] = BACKOFF_SCHEDULE,
        max_attempts: int = MAX_ATTEMPTS,
        now_factory=utcnow,
    ) -> None:
        self._repository = repository
        self._backoff = backoff
        self._max_attempts = max_attempts
        self._now = now_factory

    async def begin(
        self,
        integration_id: uuid.UUID,
        application_id: uuid.UUID,
        event_id: uuid.UUID,
        event_type: str,
    ) -> BoardDeliveryRecord:
        """Retorna o registro existente ou cria um ``pending``."""
        reference = self._now()
        record = await self._repository.find(integration_id, event_id)
        if record is not None:
            return record
        record = BoardDeliveryRecord(
            id=None,
            integration_id=integration_id,
            application_id=application_id,
            event_id=event_id,
            event_type=event_type,
            created_at=reference,
        )
        return await self._repository.save(record)

    async def finish(
        self,
        record: BoardDeliveryRecord,
        result: BoardSendResult,
    ) -> BoardDeliveryRecord:
        """Aplica o resultado; entregas terminais não são alteradas."""
        if record.status in ("success", "dead"):
            return record

        reference = self._now()
        record.attempts += 1
        record.last_status_code = result.status_code
        record.last_error = result.error

        if result.outcome == "success":
            record.status = "success"
            record.next_attempt_at = None
            record.completed_at = reference
            return await self._repository.save(record)

        if result.outcome == "dead":
            record.status = "dead"
            record.next_attempt_at = None
            record.completed_at = reference
            return await self._repository.save(record)

        if record.attempts >= self._max_attempts:
            record.status = "dead"
            record.next_attempt_at = None
            record.completed_at = reference
            return await self._repository.save(record)

        record.status = "failed"
        index = min(record.attempts - 1, len(self._backoff) - 1)
        record.next_attempt_at = reference + timedelta(
            seconds=self._backoff[index]
        )
        return await self._repository.save(record)
