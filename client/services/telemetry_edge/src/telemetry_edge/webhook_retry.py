"""Executor de retries automáticos de webhooks (#367, gap do slice H).

Decisão de retenção: o payload pendente vive em uma **sorted set Redis**
(``linx.telemetry.webhook.retries``) indexada pelo epoch de
``next_attempt_at``. Redis já é dependência do telemetry-edge (fan-out) e a
estrutura evita uma migração no banco local do tenant: ``webhook_deliveries``
continua guardando apenas o estado/contadores, como definido no H1.

Ciclo de vida de uma entrega:

1. o despacho inicial (H2) falha e agenda a entrada na ZSET;
2. este executor busca entradas vencidas com ``ZRANGEBYSCORE``, remove cada
   uma com ``ZREM`` (processamento único entre réplicas) e reenvia usando o
   mesmo ``WebhookDeliveryService`` — logo, os headers ``X-Linx-Event-Id`` e
   ``X-Linx-Delivery`` são idênticos entre tentativas;
3. ao falhar de novo, a entrada é reagendada com o ``next_attempt_at``
   devolvido pelo serviço (backoff exponencial); ao atingir ``MAX_ATTEMPTS``
   o registro vira ``dead`` e não é reagendado.

O loop é assíncrono, com pausa curta entre ciclos, e isola cada entrega em
``try/except``: uma falha nunca interrompe as demais nem o stream SSE. O loop
é parável via ``asyncio.Event`` (usado pelos testes e pelo lifespan).
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any, Protocol

from linx_shared.models.webhook_endpoint import WebhookEndpoint

from telemetry_edge.webhook_delivery import (
    WebhookDeliveryService,
    endpoint_accepts,
    utcnow,
)

logger = logging.getLogger(__name__)

RETRY_QUEUE_KEY = "linx.telemetry.webhook.retries"
DEFAULT_MAX_ATTEMPTS = 8


def _parse_datetime(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


@dataclass
class RetryEntry:
    """Payload e metadados necessários para redeliver sem tocar no DB."""

    webhook_id: uuid.UUID
    application_id: uuid.UUID
    event_id: uuid.UUID
    event_type: str
    payload: dict[str, Any]
    next_attempt_at: datetime
    attempts: int = 0

    def __post_init__(self) -> None:
        self.webhook_id = uuid.UUID(str(self.webhook_id))
        self.application_id = uuid.UUID(str(self.application_id))
        self.event_id = uuid.UUID(str(self.event_id))
        if self.next_attempt_at.tzinfo is None:
            self.next_attempt_at = self.next_attempt_at.replace(
                tzinfo=timezone.utc
            )

    def to_json(self) -> str:
        data = asdict(self)
        data["webhook_id"] = str(self.webhook_id)
        data["application_id"] = str(self.application_id)
        data["event_id"] = str(self.event_id)
        data["next_attempt_at"] = self.next_attempt_at.isoformat()
        return json.dumps(
            data,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )

    @classmethod
    def from_json(cls, raw: str) -> RetryEntry:
        data = json.loads(raw)
        data["next_attempt_at"] = _parse_datetime(data["next_attempt_at"])
        return cls(**data)

    @classmethod
    def from_delivery(
        cls,
        endpoint: WebhookEndpoint,
        event_id: uuid.UUID,
        event_type: str,
        payload: dict[str, Any],
        next_attempt_at: datetime,
        *,
        attempts: int = 0,
    ) -> RetryEntry:
        return cls(
            webhook_id=endpoint.id,
            application_id=endpoint.application_id,
            event_id=event_id,
            event_type=event_type,
            payload=payload,
            next_attempt_at=next_attempt_at,
            attempts=attempts,
        )

    def rescheduled(
        self, next_attempt_at: datetime, attempts: int
    ) -> RetryEntry:
        return RetryEntry(
            webhook_id=self.webhook_id,
            application_id=self.application_id,
            event_id=self.event_id,
            event_type=self.event_type,
            payload=self.payload,
            next_attempt_at=next_attempt_at,
            attempts=attempts,
        )


class RetryQueue(Protocol):
    """Fila de retries indexada por ``next_attempt_at``."""

    async def schedule(self, entry: RetryEntry) -> None:
        """Insere/atualiza a entrada para ser entregue no horário dado."""

    async def pop_due(self, now: datetime, limit: int) -> list[RetryEntry]:
        """Remove e devolve até ``limit`` entradas vencidas em ``now``."""

    async def pending(self) -> int:
        """Quantidade de entradas agendadas (observabilidade/testes)."""


class RedisRetryQueue:
    """Sorted set Redis por app; claim atômico via Lua (#448)."""

    def __init__(
        self,
        client: Any,
        *,
        key: str | None = None,
        app_id: str | None = None,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
        dlq_max_length: int = 1000,
    ) -> None:
        self._client = client
        self._fixed_key = key
        self._app_id = app_id
        self._max_attempts = max(int(max_attempts), 1)
        self._dlq_max = max(int(dlq_max_length), 1)

    def _key_for(self, app_id: str | None) -> str:
        if self._fixed_key:
            return self._fixed_key
        resolved = app_id or self._app_id
        if not resolved:
            return RETRY_QUEUE_KEY
        return f"{RETRY_QUEUE_KEY}.{resolved}"

    @property
    def key(self) -> str:
        return self._key_for(None)

    async def schedule(self, entry: RetryEntry) -> None:
        app_id: str | None = str(entry.application_id)
        if self._app_id is None and not self._fixed_key:
            app_id = None
        await self._client.zadd(
            self._key_for(app_id),
            {entry.to_json(): entry.next_attempt_at.timestamp()},
        )

    async def _claim_lua(
        self, app_id: str, now: datetime, limit: int
    ) -> list[RetryEntry]:
        from telemetry_edge.webhook_queue import dlq_key
        from telemetry_edge.webhook_queue import _RETRY_CLAIM_LUA

        raw_members = await self._client.eval(
            _RETRY_CLAIM_LUA,
            2,
            self._key_for(app_id),
            dlq_key(app_id),
            str(now.timestamp()),
            str(max(limit, 1)),
            str(self._max_attempts),
            str(self._dlq_max),
        )
        entries: list[RetryEntry] = []
        for member in raw_members or []:
            text = member.decode() if isinstance(member, bytes) else member
            try:
                entries.append(RetryEntry.from_json(text))
            except (TypeError, ValueError, KeyError) as exc:
                logger.error(
                    "entrada de retry inválida descartada: %s (%s)",
                    text,
                    exc,
                )
        return entries

    async def _claim_fallback(
        self, app_id: str, now: datetime, limit: int
    ) -> list[RetryEntry]:
        key = self._key_for(app_id or self._app_id)
        members = await self._client.zrangebyscore(
            key,
            "-inf",
            now.timestamp(),
            start=0,
            num=limit,
        )
        entries: list[RetryEntry] = []
        for member in members:
            removed = await self._client.zrem(key, member)
            if not removed:
                continue
            try:
                entry = RetryEntry.from_json(member)
            except (TypeError, ValueError, KeyError) as exc:
                logger.error(
                    "entrada de retry inválida descartada: %s (%s)",
                    member,
                    exc,
                )
                continue
            if entry.attempts >= self._max_attempts:
                continue
            entries.append(entry)
        return entries

    async def pop_due(
        self,
        now: datetime,
        limit: int,
        app_id: str | None = None,
    ) -> list[RetryEntry]:
        if limit <= 0:
            return []
        resolved = app_id or self._app_id
        if resolved is None:
            # Compatibilidade: entradas antigas carregam application_id.
            return await self._claim_fallback(self._app_id or "", now, limit)
        if hasattr(self._client, "eval"):
            return await self._claim_lua(str(resolved), now, limit)
        return await self._claim_fallback(str(resolved), now, limit)

    async def pop_due_for(
        self, app_id: str, now: datetime, limit: int
    ) -> list[RetryEntry]:
        return await self.pop_due(now, limit, app_id=app_id)

    async def pending(self, app_id: str | None = None) -> int:
        resolved = app_id or self._app_id
        key = self._key_for(str(resolved) if resolved else None)
        return int(await self._client.zcard(key))

    async def push_dlq(
        self, app_id: str, entry: RetryEntry, reason: str
    ) -> None:
        from telemetry_edge.webhook_queue import RedisWebhookQueue

        queue = RedisWebhookQueue(
            self._client,
            dlq_max_length=self._dlq_max,
            max_attempts=self._max_attempts,
        )
        await queue.push_dlq(
            str(app_id),
            {
                "webhook_id": str(entry.webhook_id),
                "application_id": str(entry.application_id),
                "event_id": str(entry.event_id),
                "event_type": entry.event_type,
                "payload": entry.payload,
                "attempts": entry.attempts,
            },
            reason,
        )


class EndpointLookup(Protocol):
    """Busca o endpoint pelo id antes de cada retry."""

    async def get(self, webhook_id: uuid.UUID) -> WebhookEndpoint | None:
        """Retorna o endpoint ou ``None`` quando removido."""


class WebhookRetryExecutor:
    """Loop que redelivera retries vencidos e reagenda os que falharem."""

    def __init__(
        self,
        queue: RetryQueue,
        endpoints: EndpointLookup,
        delivery: WebhookDeliveryService,
        *,
        batch_size: int = 50,
        poll_interval: float = 1.0,
        now_factory=utcnow,
        app_id: str | None = None,
    ) -> None:
        self._queue = queue
        self._endpoints = endpoints
        self._delivery = delivery
        self._batch_size = max(batch_size, 1)
        self._poll_interval = max(poll_interval, 0.05)
        self._now = now_factory
        self._app_id = app_id

    async def run_once(self, now: datetime | None = None) -> int:
        """Processa o lote vencido; retorna quantas entregas foram tentadas."""
        reference = now or self._now()
        if self._app_id is not None and hasattr(self._queue, "pop_due_for"):
            entries = await self._queue.pop_due_for(
                self._app_id, reference, self._batch_size
            )
        else:
            entries = await self._queue.pop_due(reference, self._batch_size)
        processed = 0
        for entry in entries:
            try:
                await self._process(entry, reference)
            except Exception as exc:  # noqa: BLE001
                logger.error(
                    "retry isolado falhou webhook_id=%s event_id=%s erro=%s",
                    entry.webhook_id,
                    entry.event_id,
                    exc,
                )
                continue
            processed += 1
        return processed

    async def _process(self, entry: RetryEntry, reference: datetime) -> None:
        endpoint = await self._endpoints.get(entry.webhook_id)
        if endpoint is None:
            logger.warning(
                "endpoint removido cancela retry webhook_id=%s event_id=%s",
                entry.webhook_id,
                entry.event_id,
            )
            await self._delivery.mark_dead(
                entry.webhook_id, entry.event_id, now=reference
            )
            await self._dead_letter(entry, "endpoint_removed")
            return
        if not endpoint_accepts(endpoint, entry.event_type):
            logger.info(
                "endpoint desabilitado/desinscrito cancela retry "
                "webhook_id=%s event_id=%s",
                entry.webhook_id,
                entry.event_id,
            )
            await self._delivery.mark_dead(
                entry.webhook_id, entry.event_id, now=reference
            )
            await self._dead_letter(entry, "endpoint_disabled")
            return

        record = await self._delivery.deliver(
            endpoint,
            entry.event_id,
            entry.event_type,
            entry.payload,
            now=reference,
        )
        if record is None:
            return
        if record.status == "failed" and record.next_attempt_at is not None:
            await self._queue.schedule(
                entry.rescheduled(record.next_attempt_at, record.attempts)
            )
        elif record.status == "dead":
            await self._dead_letter(
                entry.rescheduled(reference, record.attempts), "max_attempts"
            )

    async def _dead_letter(self, entry: RetryEntry, reason: str) -> None:
        push = getattr(self._queue, "push_dlq", None)
        if push is None:
            return
        try:
            await push(entry.application_id, entry, reason)
        except Exception as exc:  # noqa: BLE001
            logger.error(
                "falha ao gravar DLQ webhook_id=%s event_id=%s erro=%s",
                entry.webhook_id,
                entry.event_id,
                exc,
            )

    async def run(self, stop_event: asyncio.Event | None = None) -> None:
        """Loop contínuo parável; nunca deixa exceção escapar."""
        stop = stop_event or asyncio.Event()
        while not stop.is_set():
            try:
                processed = await self.run_once()
            except Exception as exc:  # noqa: BLE001
                logger.error("executor de retries falhou: %s", exc)
                processed = 0
            if processed == 0:
                try:
                    await asyncio.wait_for(
                        stop.wait(),
                        timeout=self._poll_interval,
                    )
                except asyncio.TimeoutError:
                    continue
