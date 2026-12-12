"""Executor de retries automáticos de webhooks (#367, gap do slice H).

Decisão de retenção: o payload pendente vive em uma **sorted set Redis**
(``linx.telemetry.webhook.retries``) indexada pelo epoch de
``next_attempt_at``. Redis já é dependência do telemetry-edge (fan-out) e a
estrutura evita uma migração no Postgres principal: ``webhook_deliveries``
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
    """Sorted set Redis: score = epoch, membro = JSON da entrada."""

    def __init__(self, client: Any, *, key: str = RETRY_QUEUE_KEY) -> None:
        self._client = client
        self._key = key

    @property
    def key(self) -> str:
        return self._key

    async def schedule(self, entry: RetryEntry) -> None:
        await self._client.zadd(
            self._key,
            {entry.to_json(): entry.next_attempt_at.timestamp()},
        )

    async def pop_due(self, now: datetime, limit: int) -> list[RetryEntry]:
        if limit <= 0:
            return []
        members = await self._client.zrangebyscore(
            self._key,
            "-inf",
            now.timestamp(),
            start=0,
            num=limit,
        )
        entries: list[RetryEntry] = []
        for member in members:
            # ZREM é a reserva: entre réplicas só quem removeu processa.
            removed = await self._client.zrem(self._key, member)
            if not removed:
                continue
            try:
                entries.append(RetryEntry.from_json(member))
            except (TypeError, ValueError, KeyError) as exc:
                logger.error(
                    "entrada de retry inválida descartada: %s (%s)",
                    member,
                    exc,
                )
        return entries

    async def pending(self) -> int:
        return int(await self._client.zcard(self._key))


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
    ) -> None:
        self._queue = queue
        self._endpoints = endpoints
        self._delivery = delivery
        self._batch_size = max(batch_size, 1)
        self._poll_interval = max(poll_interval, 0.05)
        self._now = now_factory

    async def run_once(self, now: datetime | None = None) -> int:
        """Processa o lote vencido; retorna quantas entregas foram tentadas."""
        reference = now or self._now()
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

    async def _process(
        self, entry: RetryEntry, reference: datetime
    ) -> None:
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
            return

        record = await self._delivery.deliver(
            endpoint,
            entry.event_id,
            entry.event_type,
            entry.payload,
            now=reference,
        )
        if (
            record is not None
            and record.status == "failed"
            and record.next_attempt_at is not None
        ):
            await self._queue.schedule(
                entry.rescheduled(record.next_attempt_at, record.attempts)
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
