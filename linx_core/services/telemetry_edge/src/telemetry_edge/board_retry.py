"""Fila de retry das entregas de board em sorted set Redis.

A entrada guarda o lote já transformado (``OutboundTelemetry`` serializado)
para reenviar sem reconsultar o store central.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any

RETRY_QUEUE_KEY = "linx.telemetry.board.retries"


def _parse_datetime(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


@dataclass
class BoardRetryEntry:
    """Lote pendente de uma integração/device."""

    integration_id: uuid.UUID
    application_id: uuid.UUID
    device_name: str
    events: list[dict[str, Any]]
    next_attempt_at: datetime
    attempts: int = 0

    def __post_init__(self) -> None:
        self.integration_id = uuid.UUID(str(self.integration_id))
        self.application_id = uuid.UUID(str(self.application_id))
        if self.next_attempt_at.tzinfo is None:
            self.next_attempt_at = self.next_attempt_at.replace(
                tzinfo=timezone.utc
            )

    def to_json(self) -> str:
        data = asdict(self)
        data["integration_id"] = str(self.integration_id)
        data["application_id"] = str(self.application_id)
        data["next_attempt_at"] = self.next_attempt_at.isoformat()
        return json.dumps(data, separators=(",", ":"), default=str)


class RedisBoardRetryQueue:
    """Agenda e drena retries por ``next_attempt_at``."""

    def __init__(self, client: Any, key: str = RETRY_QUEUE_KEY) -> None:
        self._client = client
        self._key = key

    @staticmethod
    def from_json(raw: str) -> BoardRetryEntry:
        data = json.loads(raw)
        return BoardRetryEntry(
            integration_id=data["integration_id"],
            application_id=data["application_id"],
            device_name=data["device_name"],
            events=list(data.get("events") or []),
            next_attempt_at=_parse_datetime(data["next_attempt_at"]),
            attempts=int(data.get("attempts") or 0),
        )

    def _score(self, entry: BoardRetryEntry) -> float:
        return entry.next_attempt_at.timestamp()

    async def schedule(self, entry: BoardRetryEntry) -> None:
        await self._client.zadd(
            self._key,
            {entry.to_json(): self._score(entry)},
        )

    async def drain_due(
        self,
        *,
        now: datetime | None = None,
        limit: int = 50,
    ) -> list[BoardRetryEntry]:
        reference = now or datetime.now(timezone.utc)
        raw_entries = await self._client.zrangebyscore(
            self._key,
            "-inf",
            reference.timestamp(),
            start=0,
            num=max(limit, 1),
        )
        entries: list[BoardRetryEntry] = []
        for raw in raw_entries:
            removed = await self._client.zrem(self._key, raw)
            if not removed:
                continue
            entries.append(self.from_json(raw))
        return entries
