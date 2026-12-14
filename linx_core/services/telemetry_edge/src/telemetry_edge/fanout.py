"""Fan-out de telemetria por aplicação (#367, G3).

Decisão: **Redis pub/sub** para o stream ao vivo (SSE, slice I) e uma **lista
Redis por app** para enfileirar a entrega de webhooks (slice H). Redis foi
escolhido em vez de dicionários em memória porque o telemetry-edge pode rodar
com mais de uma réplica: a publicação precisa alcançar o processo que mantém
a conexão SSE aberta, independentemente de qual réplica consumiu o evento.

Isolamento: nomes de canal e de fila incluem o ``app_id``. O ``app_id`` é
sempre argumento explícito (nunca lido do payload), então um item de uma app
não pode ser publicado no canal de outra.
"""

from __future__ import annotations

import json
import logging
from typing import Any, AsyncIterator

import redis.asyncio as redis_asyncio

from telemetry_edge.models import TelemetryItem

logger = logging.getLogger(__name__)

_CHANNEL_PREFIX = "linx.telemetry.stream"
_WEBHOOK_PREFIX = "linx.telemetry.webhooks"
BOARD_QUEUE_PREFIX = "linx.telemetry.boards"


def stream_channel(app_id: str) -> str:
    return f"{_CHANNEL_PREFIX}.{app_id}"


def webhook_queue(app_id: str) -> str:
    return f"{_WEBHOOK_PREFIX}.{app_id}"


def board_queue(app_id: str) -> str:
    return f"{BOARD_QUEUE_PREFIX}.{app_id}"


def _encode(app_id: str, item: TelemetryItem) -> str:
    data = {"app_id": app_id, **item.to_dict()}
    return json.dumps(data, separators=(",", ":"), default=str)


class Fanout:
    """Publica para assinantes da mesma app e enfileira webhooks."""

    def __init__(
        self,
        redis_url: str,
        *,
        client: Any | None = None,
    ) -> None:
        if not (redis_url or "").strip() and client is None:
            raise ValueError("EXT_REDIS_URL é obrigatório para o fan-out")
        self._redis_url = redis_url
        self._client = client

    @property
    def client(self) -> Any:
        if self._client is None:
            raise RuntimeError("Fanout.connect() não foi chamado")
        return self._client

    async def connect(self) -> None:
        if self._client is None:
            self._client = redis_asyncio.Redis.from_url(
                self._redis_url,
                decode_responses=True,
                socket_connect_timeout=2,
                socket_timeout=2,
            )
            await self._client.ping()

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def publish(self, app_id: str, item: TelemetryItem) -> int:
        """Difunde ao stream da app e enfileira o evento para webhooks.

        Retorna o número de assinantes que receberam o evento no canal.
        """
        if not (app_id or "").strip():
            raise ValueError("app_id é obrigatório")
        payload = _encode(app_id, item)
        receivers = await self.client.publish(stream_channel(app_id), payload)
        await self.client.rpush(webhook_queue(app_id), payload)
        await self.client.rpush(board_queue(app_id), payload)
        return int(receivers)

    async def subscribe(self, app_id: str) -> AsyncIterator[TelemetryItem]:
        """Assina o stream da app; encerra ao cancelar o iterador.

        Entrega somente eventos da app assinada: o ``app_id`` vem do canal,
        não do corpo da mensagem.
        """
        if not (app_id or "").strip():
            raise ValueError("app_id é obrigatório")
        pubsub = self.client.pubsub()
        channel = stream_channel(app_id)
        await pubsub.subscribe(channel)
        try:
            while True:
                message = await pubsub.get_message(
                    ignore_subscribe_messages=True,
                    timeout=0.5,
                )
                if message is None:
                    continue
                data = json.loads(message["data"])
                if data.get("app_id") != app_id:
                    logger.warning(
                        "evento com app_id divergente no canal %s descartado",
                        channel,
                    )
                    continue
                yield TelemetryItem.from_dict(data)
        finally:
            try:
                await pubsub.unsubscribe(channel)
            finally:
                await pubsub.aclose()

    async def dequeue_webhook(self, app_id: str) -> dict[str, Any] | None:
        """Retira o próximo evento da fila de webhooks da app (slice H)."""
        raw = await self.client.lpop(webhook_queue(app_id))
        if raw is None:
            return None
        return json.loads(raw)

    async def dequeue_board(self, app_id: str) -> dict[str, Any] | None:
        """Retira o próximo evento da fila de boards da app."""
        raw = await self.client.lpop(board_queue(app_id))
        if raw is None:
            return None
        return json.loads(raw)
