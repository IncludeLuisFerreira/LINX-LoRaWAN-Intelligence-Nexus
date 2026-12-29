"""Fan-out de telemetria por aplicação (#367, G3; #447 stream durável).

O stream ao vivo usa **Redis Streams** por aplicação: cada publicação recebe um
stream ID monotónico (mas não contíguo) e cada conexão SSE lê o stream com
``XREAD BLOCK`` sem consumer group. Assim várias réplicas do telemetry-edge
veem os mesmos eventos e uma reconexão pode retomar a partir do último stream
ID conhecido. O stream tem retenção curta explícita (``stream_maxlen``); o
TimescaleDB local do tenant é a fonte de verdade e cobre eventos já podados.

Os webhooks continuam numa **lista Redis por app** (slice H). Nomes de stream e
de fila incluem o ``app_id``; o ``app_id`` é sempre argumento explícito e o
payload é revalidado contra o canal, impedindo que uma app escreva no stream de
outra.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass
from typing import Any, AsyncIterator

import redis.asyncio as redis_asyncio
from linx_shared.observability.emf import EmfEmitter, MetricSample
from linx_shared.observability.metrics import (
    METRIC_EDGE_FANOUT_ERRORS,
    METRIC_EDGE_LATENCY,
    METRIC_STREAM_ACTIVE_CONNECTIONS,
    METRIC_STREAM_CONNECTIONS_CLOSED,
    METRIC_STREAM_CONNECTIONS_OPENED,
    METRIC_STREAM_PUBLISHED,
    SERVICE_TELEMETRY_EDGE,
)
from redis.exceptions import TimeoutError as RedisTimeoutError

from telemetry_edge.models import TelemetryItem

logger = logging.getLogger(__name__)

_CHANNEL_PREFIX = "linx.telemetry.stream"
_WEBHOOK_PREFIX = "linx.telemetry.webhooks"
_ZERO_ID = "0-0"


def stream_channel(app_id: str) -> str:
    """Nome da stream Redis (e do canal lógico) da aplicação."""
    return f"{_CHANNEL_PREFIX}.{app_id}"


def webhook_queue(app_id: str) -> str:
    return f"{_WEBHOOK_PREFIX}.{app_id}"


def stream_id_key(value: str) -> tuple[int, int]:
    """Converte um stream ID ``ms-seq`` em tupla comparável."""
    try:
        millis, sequence = value.split("-", 1)
        return int(millis), int(sequence)
    except (AttributeError, ValueError) as exc:
        raise ValueError(f"stream ID inválido: {value!r}") from exc


def is_stream_id(value: str) -> bool:
    try:
        stream_id_key(value)
    except ValueError:
        return False
    return True


@dataclass(frozen=True)
class StreamEvent:
    """Evento lido do stream, com o ID que o identifica no Redis."""

    stream_id: str
    app_id: str
    item: TelemetryItem
    cursor: str


@dataclass(frozen=True)
class StreamTrimmed:
    """Aviso quando o último ID lido ficou atrás do início do stream."""

    app_id: str
    last_id: str
    oldest_id: str | None


StreamUpdate = StreamEvent | StreamTrimmed


def _encode_item(app_id: str, item: TelemetryItem) -> str:
    data = {"app_id": app_id, **item.to_dict()}
    return json.dumps(data, separators=(",", ":"), default=str)


def _encode_stream_event(app_id: str, item: TelemetryItem) -> str:
    """Payload do stream: inclui o cursor composto usado no replay/backfill."""
    data = {
        "app_id": app_id,
        "cursor": item.cursor,
        **item.to_dict(),
    }
    return json.dumps(data, separators=(",", ":"), default=str)


class Fanout:
    """Publica para o stream durável da app e enfileira webhooks."""

    def __init__(
        self,
        redis_url: str,
        *,
        client: Any | None = None,
        block_ms: int = 1000,
        max_connections: int = 100,
        maxlen: int = 1000,
        read_count: int = 100,
        webhook_queue: Any | None = None,
        app_id: str | None = None,
        emitter: EmfEmitter | None = None,
    ) -> None:
        if not (redis_url or "").strip() and client is None:
            raise ValueError("EXT_REDIS_URL é obrigatório para o fan-out")
        if block_ms < 1:
            raise ValueError("block_ms deve ser positivo")
        if max_connections < 1:
            raise ValueError("max_connections deve ser positivo")
        if maxlen < 1:
            raise ValueError("maxlen deve ser positivo")
        if read_count < 1:
            raise ValueError("read_count deve ser positivo")
        self._redis_url = redis_url
        self._client = client
        self._block_ms = int(block_ms)
        self._max_connections = int(max_connections)
        self._maxlen = int(maxlen)
        self._read_count = int(read_count)
        self._semaphore = asyncio.Semaphore(self._max_connections)
        self._active_connections = 0
        self._webhook_queue = webhook_queue
        self.app_id = app_id
        self._emitter = emitter or EmfEmitter(
            SERVICE_TELEMETRY_EDGE, app_id=app_id
        )

    def _emitter_for(self, app_id: str) -> EmfEmitter:
        if self._emitter.app_id == app_id:
            return self._emitter
        return self._emitter.with_context(app_id=app_id)

    @property
    def client(self) -> Any:
        if self._client is None:
            raise RuntimeError("Fanout.connect() não foi chamado")
        return self._client

    @property
    def active_connections(self) -> int:
        return self._active_connections

    @property
    def block_ms(self) -> int:
        return self._block_ms

    @property
    def maxlen(self) -> int:
        return self._maxlen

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

    @property
    def webhook_queue(self) -> Any | None:
        return self._webhook_queue

    def set_webhook_queue(self, queue: Any) -> None:
        self._webhook_queue = queue

    async def publish(self, app_id: str, item: TelemetryItem) -> str:
        """Anexa o evento ao stream da app e enfileira-o para webhooks.

        Retorna o stream ID atribuído pelo ``XADD``; cada conexão SSE lê o
        stream de forma independente (sem pub/sub efémero).
        """
        from telemetry_edge.webhook_queue import make_envelope

        if not (app_id or "").strip():
            raise ValueError("app_id é obrigatório")
        started = time.monotonic()
        stream_payload = _encode_stream_event(app_id, item)
        event = {"app_id": app_id, **item.to_dict()}
        try:
            stream_id = await self.client.xadd(
                stream_channel(app_id),
                {"data": stream_payload},
                maxlen=self._maxlen,
                approximate=True,
            )
            if self._webhook_queue is not None:
                await self._webhook_queue.enqueue(make_envelope(app_id, event))
            else:
                await self.client.rpush(
                    webhook_queue(app_id),
                    make_envelope(app_id, event).to_json(),
                )
        except Exception:
            self._emitter_for(app_id).emit_metric(
                METRIC_EDGE_FANOUT_ERRORS, 1, "Count"
            )
            raise
        elapsed_ms = max(0.0, (time.monotonic() - started) * 1000.0)
        self._emitter_for(app_id).emit(
            [
                MetricSample(METRIC_STREAM_PUBLISHED, 1, "Count"),
                MetricSample(METRIC_EDGE_LATENCY, elapsed_ms, "Milliseconds"),
            ]
        )
        return str(stream_id)

    async def enqueue_webhook(
        self, app_id: str, event: dict[str, Any]
    ) -> None:
        from telemetry_edge.webhook_queue import make_envelope

        if not (app_id or "").strip():
            raise ValueError("app_id é obrigatório")
        if self._webhook_queue is not None:
            await self._webhook_queue.enqueue(make_envelope(app_id, event))
        else:
            await self.client.rpush(
                webhook_queue(app_id), make_envelope(app_id, event).to_json()
            )

    def _decode_entry(
        self, app_id: str, entry_id: str, fields: Any
    ) -> StreamEvent | None:
        raw = fields.get("data") if isinstance(fields, dict) else None
        if raw is None:
            logger.warning(
                "entrada %s sem campo data no stream da app descartada",
                entry_id,
            )
            return None
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            logger.warning(
                "entrada %s com JSON inválido no stream da app descartada",
                entry_id,
            )
            return None
        if data.get("app_id") != app_id:
            logger.warning(
                "evento com app_id divergente no stream da app descartado"
            )
            return None
        try:
            item = TelemetryItem.from_dict(data)
        except (KeyError, TypeError, ValueError):
            logger.warning(
                "entrada %s com payload inválido no stream descartada",
                entry_id,
            )
            return None
        cursor = data.get("cursor")
        if not isinstance(cursor, str) or not cursor:
            cursor = item.cursor
        return StreamEvent(
            stream_id=entry_id,
            app_id=app_id,
            item=item,
            cursor=cursor,
        )

    async def entry_by_id(
        self, app_id: str, stream_id: str
    ) -> StreamEvent | None:
        """Busca uma entrada pelo stream ID; ``None`` se já foi podada."""
        rows = await self.client.xrange(
            stream_channel(app_id),
            min=stream_id,
            max=stream_id,
            count=1,
        )
        if not rows:
            return None
        entry_id, fields = rows[0]
        return self._decode_entry(app_id, entry_id, fields)

    async def oldest_entry(self, app_id: str) -> StreamEvent | None:
        rows = await self.client.xrange(
            stream_channel(app_id), min="-", max="+", count=1
        )
        if not rows:
            return None
        entry_id, fields = rows[0]
        return self._decode_entry(app_id, entry_id, fields)

    async def last_entry(self, app_id: str) -> StreamEvent | None:
        """Último entry do stream (watermark atómico de ID + cursor)."""
        rows = await self.client.xrevrange(
            stream_channel(app_id), max="+", min="-", count=1
        )
        if not rows:
            return None
        entry_id, fields = rows[0]
        return self._decode_entry(app_id, entry_id, fields)

    async def range_events(
        self,
        app_id: str,
        *,
        after_id: str | None = None,
        until_id: str | None = None,
    ) -> list[StreamEvent]:
        """Lê entries retidos no intervalo ``(after_id, until_id]``."""
        key = stream_channel(app_id)
        cursor = (
            "-"
            if after_id is None or after_id in ("0", "0-0")
            else f"({after_id}"
        )
        upper = until_id or "+"
        events: list[StreamEvent] = []
        while True:
            rows = await self.client.xrange(
                key, min=cursor, max=upper, count=self._read_count
            )
            if not rows:
                break
            for entry_id, fields in rows:
                entry_id = str(entry_id)
                event = self._decode_entry(app_id, entry_id, fields)
                if event is not None:
                    events.append(event)
            last_id = str(rows[-1][0])
            if len(rows) < self._read_count or (
                until_id is not None and last_id == until_id
            ):
                break
            cursor = f"({last_id}"
        return events

    async def _oldest_id(self, app_id: str) -> str | None:
        rows = await self.client.xrange(
            stream_channel(app_id), min="-", max="+", count=1
        )
        if not rows:
            return None
        entry_id, _ = rows[0]
        return str(entry_id)

    def _new_reader(self) -> tuple[Any, bool]:
        """Cliente dedicado para ``XREAD BLOCK`` (sem timeout curto)."""
        if not (self._redis_url or "").strip():
            return self.client, False
        reader = redis_asyncio.Redis.from_url(
            self._redis_url,
            decode_responses=True,
            socket_connect_timeout=2,
            socket_timeout=None,
        )
        return reader, True

    async def subscribe(
        self,
        app_id: str,
        *,
        after_id: str | None = None,
    ) -> AsyncIterator[StreamUpdate]:
        """Lê o stream da app a partir de ``after_id`` (exclusivo).

        ``after_id`` ausente inicia em ``$`` (somente eventos novos). Cada
        iterador abre o seu próprio cliente Redis e ocupa uma vaga do limite de
        conexões até ser fechado/cancelado. Quando o último ID lido fica atrás
        do primeiro entry disponível, emite ``StreamTrimmed`` em vez de assumir
        contiguidade numérica de IDs.
        """
        if not (app_id or "").strip():
            raise ValueError("app_id é obrigatório")
        if after_id is not None and after_id != "$":
            stream_id_key(after_id)
        await self._semaphore.acquire()
        self._active_connections += 1
        self._emitter_for(app_id).emit(
            [
                MetricSample(METRIC_STREAM_CONNECTIONS_OPENED, 1, "Count"),
                MetricSample(
                    METRIC_STREAM_ACTIVE_CONNECTIONS,
                    self._active_connections,
                    "Count",
                ),
            ]
        )
        reader: Any = None
        owns_reader = False
        try:
            reader, owns_reader = self._new_reader()
            key = stream_channel(app_id)
            cursor = "$" if after_id is None else after_id
            last_notice: tuple[str, str | None] | None = None
            while True:
                if cursor not in ("$", _ZERO_ID):
                    oldest_id = await self._oldest_id(app_id)
                    stale = oldest_id is None or (
                        stream_id_key(cursor) < stream_id_key(oldest_id)
                    )
                    if stale:
                        notice_key = (cursor, oldest_id)
                        if notice_key != last_notice:
                            last_notice = notice_key
                            yield StreamTrimmed(
                                app_id=app_id,
                                last_id=cursor,
                                oldest_id=oldest_id,
                            )
                try:
                    response = await reader.xread(
                        {key: cursor},
                        count=self._read_count,
                        block=self._block_ms,
                    )
                except (asyncio.TimeoutError, RedisTimeoutError):
                    continue
                if not response:
                    continue
                for _stream_name, entries in response:
                    for entry_id, fields in entries:
                        entry_id = str(entry_id)
                        cursor = entry_id
                        last_notice = None
                        event = self._decode_entry(app_id, entry_id, fields)
                        if event is not None:
                            yield event
        finally:
            if reader is not None and owns_reader:
                try:
                    await reader.aclose()
                except Exception:  # noqa: BLE001
                    logger.debug("falha ao fechar leitor Redis do stream")
            self._active_connections -= 1
            self._semaphore.release()
            self._emitter_for(app_id).emit(
                [
                    MetricSample(METRIC_STREAM_CONNECTIONS_CLOSED, 1, "Count"),
                    MetricSample(
                        METRIC_STREAM_ACTIVE_CONNECTIONS,
                        self._active_connections,
                        "Count",
                    ),
                ]
            )

    async def dequeue_webhook(self, app_id: str) -> dict[str, Any] | None:
        from telemetry_edge.webhook_queue import QueueEnvelope

        raw = await self.client.lpop(webhook_queue(app_id))
        if raw is None:
            return None
        try:
            env = QueueEnvelope.from_json(raw)
            return env.payload
        except (ValueError, KeyError):
            return json.loads(raw)
