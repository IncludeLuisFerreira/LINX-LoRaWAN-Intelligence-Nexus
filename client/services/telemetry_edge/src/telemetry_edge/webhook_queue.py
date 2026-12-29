# flake8: noqa: E501
"""Fila durável at-least-once de webhooks com scripts Lua atômicos (#448).

Envelope imutável na fila: ``{delivery_id, event_id, app_id, enqueued_at,
payload[, webhook_id]}``. O estado mutável de cada entrega (token, consumer,
attempt, lease) vive em um hash separado ``...:lease:<delivery_id>``; o
envelope nunca é reescrito. A lista ``processing:<consumer_id>`` guarda os
envelopes em voo; ack/reaper removem por ``delivery_id`` validando token em
Lua (nunca por payload sem validação).

Todas as chaves são escopadas por app (``.<app_id>``) e o ``app_id`` vem
sempre da configuração/autenticação, nunca do corpo do evento.
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from linx_shared.observability.emf import EmfEmitter
from linx_shared.observability.metrics import (
    METRIC_WEBHOOK_QUEUE_ENQUEUED,
    METRIC_WEBHOOK_QUEUE_TRIMMED,
    SERVICE_TELEMETRY_EDGE,
)

logger = logging.getLogger(__name__)

WEBHOOK_QUEUE_PREFIX = "linx.telemetry.webhooks"
WEBHOOK_RETRY_PREFIX = "linx.telemetry.webhook.retries"
WEBHOOK_DLQ_PREFIX = "linx.telemetry.webhook.dlq"
WEBHOOK_REPLAY_LIMIT_PREFIX = "linx.telemetry.webhook.replay-limit"
EVENT_NAMESPACE = uuid.UUID("1b2c3d4e-5f60-4718-9a2b-3c4d5e6f7081")
EXPIRED_SENTINEL = "__LINX_EXPIRED__"


def queue_key(app_id: str) -> str:
    return f"{WEBHOOK_QUEUE_PREFIX}.{app_id}"


def processing_key(app_id: str, consumer_id: str) -> str:
    return f"{WEBHOOK_QUEUE_PREFIX}.{app_id}:processing:{consumer_id}"


def processing_prefix(app_id: str) -> str:
    return f"{WEBHOOK_QUEUE_PREFIX}.{app_id}:processing:"


def lease_prefix(app_id: str) -> str:
    return f"{WEBHOOK_QUEUE_PREFIX}.{app_id}:lease:"


def lease_key(app_id: str, delivery_id: str) -> str:
    return f"{lease_prefix(app_id)}{delivery_id}"


def attempts_prefix(app_id: str) -> str:
    return f"{WEBHOOK_QUEUE_PREFIX}.{app_id}:attempts:"


def attempts_key(app_id: str, delivery_id: str) -> str:
    return f"{attempts_prefix(app_id)}{delivery_id}"


def consumers_key(app_id: str) -> str:
    return f"{WEBHOOK_QUEUE_PREFIX}.{app_id}:consumers"


def retry_key(app_id: str) -> str:
    return f"{WEBHOOK_RETRY_PREFIX}.{app_id}"


def dlq_key(app_id: str) -> str:
    return f"{WEBHOOK_DLQ_PREFIX}.{app_id}"


def replay_limit_key(app_id: str) -> str:
    return f"{WEBHOOK_REPLAY_LIMIT_PREFIX}.{app_id}"


@dataclass
class QueueMetrics:
    enqueued: int = 0
    trimmed: int = 0
    expired: int = 0
    dead_lettered: int = 0
    reclaimed: int = 0
    acked: int = 0
    consumers_gc: int = 0


METRICS = QueueMetrics()


def reset_metrics() -> None:
    for field in METRICS.__dataclass_fields__:
        setattr(METRICS, field, 0)


def event_identity(app_id: str, event: dict[str, Any]) -> uuid.UUID:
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


@dataclass
class QueueEnvelope:
    delivery_id: str
    event_id: str
    app_id: str
    enqueued_at: float
    payload: dict[str, Any]
    webhook_id: str | None = None

    def to_json(self) -> str:
        data = {
            "delivery_id": self.delivery_id,
            "event_id": self.event_id,
            "app_id": self.app_id,
            "enqueued_at": self.enqueued_at,
            "payload": self.payload,
        }
        if self.webhook_id:
            data["webhook_id"] = self.webhook_id
        return json.dumps(data, separators=(",", ":"), default=str)

    @classmethod
    def from_json(cls, raw: str) -> QueueEnvelope:
        data = json.loads(raw)
        return cls(
            delivery_id=str(data["delivery_id"]),
            event_id=str(data["event_id"]),
            app_id=str(data["app_id"]),
            enqueued_at=float(data["enqueued_at"]),
            payload=dict(data["payload"]),
            webhook_id=data.get("webhook_id"),
        )


def make_envelope(
    app_id: str,
    event: dict[str, Any],
    *,
    delivery_id: str | None = None,
    event_id: str | None = None,
    webhook_id: str | None = None,
    now: float | None = None,
) -> QueueEnvelope:
    eid = event_id or str(event_identity(app_id, event))
    did = delivery_id or str(
        uuid.uuid5(
            EVENT_NAMESPACE, f"delivery:{app_id}:{eid}:{webhook_id or '*'}"
        )
    )
    return QueueEnvelope(
        delivery_id=did,
        event_id=eid,
        app_id=app_id,
        enqueued_at=time.time() if now is None else now,
        payload=event,
        webhook_id=webhook_id,
    )


# --- Lua scripts ---------------------------------------------------------

_CLAIM_LUA = """
-- KEYS[1]=queue, KEYS[2]=processing, KEYS[3]=lease prefix, KEYS[4]=dlq,
-- KEYS[5]=attempts prefix
-- ARGV[1]=now, ARGV[2]=max_age, ARGV[3]=ttl_s, ARGV[4]=token,
-- ARGV[5]=consumer, ARGV[6]=dlq_max, ARGV[7]=attempts_ttl_ms
local member = redis.call('LMOVE', KEYS[1], KEYS[2], 'LEFT', 'RIGHT')
if not member then return nil end
local ok, env = pcall(cjson.decode, member)
if not ok or type(env) ~= 'table' or not env['delivery_id'] then
  redis.call('LREM', KEYS[2], 1, member)
  return 'INVALID'
end
local lid = tostring(env['delivery_id'])
local now = tonumber(ARGV[1])
local enq = tonumber(env['enqueued_at'] or now)
local max_age = tonumber(ARGV[2])
local lk = KEYS[3] .. lid
local ak = KEYS[5] .. lid
if max_age > 0 and enq and (now - enq) > max_age then
  redis.call('LREM', KEYS[2], 1, member)
  local dlq_entry = cjson.encode({delivery_id=lid, event_id=env['event_id'], app_id=env['app_id'], webhook_id=env['webhook_id'], enqueued_at=env['enqueued_at'], payload=env['payload'], dead_reason='expired', failed_at=now})
  redis.call('RPUSH', KEYS[4], dlq_entry)
  local dlen = redis.call('LLEN', KEYS[4])
  local dmax = tonumber(ARGV[6])
  if dmax > 0 and dlen > dmax then redis.call('LTRIM', KEYS[4], dlen - dmax, -1) end
  redis.call('DEL', lk)
  redis.call('DEL', ak)
  return '__LINX_EXPIRED__'
end
local prev = tonumber(redis.call('HGET', lk, 'attempt') or '0')
if prev == 0 then prev = tonumber(redis.call('GET', ak) or '0') end
local attempt = prev + 1
local ttl = tonumber(ARGV[3])
local expires = now + ttl
local ttl_ms = tostring(ttl * 1000)
local att_ms = tonumber(ARGV[7])
redis.call('HSET', lk,
  'delivery_id', lid,
  'token', ARGV[4],
  'consumer_id', ARGV[5],
  'attempt', attempt,
  'state', 'inflight',
  'expires_at', expires,
  'enqueued_at', tostring(enq),
  'event_id', tostring(env['event_id'] or ''),
  'webhook_id', tostring(env['webhook_id'] or ''),
  'envelope', member)
redis.call('PEXPIRE', lk, ttl_ms)
if att_ms > 0 then
  redis.call('SET', ak, attempt, 'PX', att_ms)
else
  redis.call('SET', ak, attempt)
end
return member
"""

_ACK_LUA = """
-- KEYS[1]=processing list, KEYS[2]=lease key, KEYS[3]=attempts key
-- ARGV[1]=token, ARGV[2]=delivery_id
local token = redis.call('HGET', KEYS[2], 'token')
local state = redis.call('HGET', KEYS[2], 'state')
if token ~= ARGV[1] or state ~= 'inflight' then return 0 end
local members = redis.call('LRANGE', KEYS[1], 0, -1)
local removed = 0
for _, member in ipairs(members) do
  local ok, env = pcall(cjson.decode, member)
  if ok and type(env) == 'table' and tostring(env['delivery_id']) == ARGV[2] then
    removed = redis.call('LREM', KEYS[1], 1, member)
    if removed > 0 then break end
  end
end
if removed > 0 then
  redis.call('DEL', KEYS[2])
  redis.call('DEL', KEYS[3])
  return 1
end
return 0
"""

_EXTEND_LUA = """
-- KEYS[1]=lease key; ARGV[1]=token, ARGV[2]=new expires_at, ARGV[3]=ttl_ms
local token = redis.call('HGET', KEYS[1], 'token')
local state = redis.call('HGET', KEYS[1], 'state')
if token ~= ARGV[1] or state ~= 'inflight' then return 0 end
redis.call('HSET', KEYS[1], 'expires_at', ARGV[2])
redis.call('PEXPIRE', KEYS[1], ARGV[3])
return 1
"""

_REAP_LUA = """
-- KEYS[1]=processing, KEYS[2]=queue, KEYS[3]=dlq,
-- KEYS[4]=lease prefix, KEYS[5]=attempts prefix
-- ARGV[1]=now, ARGV[2]=max_attempts, ARGV[3]=dlq_max,
-- ARGV[4]=max_length, ARGV[5]=ttl_ms, ARGV[6]=att_ms
local members = redis.call('LRANGE', KEYS[1], 0, -1)
local now = tonumber(ARGV[1])
local max_attempts = tonumber(ARGV[2])
local dlq_max = tonumber(ARGV[3])
local max_len = tonumber(ARGV[4])
local ttl_ms = ARGV[5]
local att_ms = tonumber(ARGV[6])
local requeued = 0
local dead = 0
for _, member in ipairs(members) do
  local ok, env = pcall(cjson.decode, member)
  if not ok or type(env) ~= 'table' or not env['delivery_id'] then
    redis.call('LREM', KEYS[1], 1, member)
  else
    local lid = tostring(env['delivery_id'])
    local lk = KEYS[4] .. lid
    local ak = KEYS[5] .. lid
    local lease_exists = redis.call('EXISTS', lk)
    local expired = true
    local state = ''
    local attempt = 0
    if lease_exists == 1 then
      state = redis.call('HGET', lk, 'state') or ''
      attempt = tonumber(redis.call('HGET', lk, 'attempt') or '0')
      local exp = tonumber(redis.call('HGET', lk, 'expires_at') or '0')
      if state == 'inflight' and exp > now then
        expired = false
      elseif state == 'queued' then
        expired = false
      end
    end
    if attempt == 0 then attempt = tonumber(redis.call('GET', ak) or '0') end
    if expired then
      redis.call('LREM', KEYS[1], 1, member)
      if attempt >= max_attempts and max_attempts > 0 then
        local dlq_entry = cjson.encode({delivery_id=lid, event_id=env['event_id'], app_id=env['app_id'], webhook_id=env['webhook_id'], enqueued_at=env['enqueued_at'], payload=env['payload'], dead_reason='max_attempts', failed_at=now, attempts=attempt})
        redis.call('RPUSH', KEYS[3], dlq_entry)
        redis.call('DEL', lk)
        redis.call('DEL', ak)
        dead = dead + 1
      else
        redis.call('RPUSH', KEYS[2], member)
        redis.call('HSET', lk, 'state', 'queued', 'token', '', 'consumer_id', '', 'expires_at', '0', 'attempt', attempt, 'envelope', member)
        redis.call('PEXPIRE', lk, ttl_ms)
        if att_ms > 0 then
          redis.call('SET', ak, attempt, 'PX', att_ms)
        else
          redis.call('SET', ak, attempt)
        end
        requeued = requeued + 1
      end
    end
  end
end
local trimmed_queue = 0
if max_len > 0 then
  local qlen = redis.call('LLEN', KEYS[2])
  if qlen > max_len then
    trimmed_queue = qlen - max_len
    redis.call('LTRIM', KEYS[2], trimmed_queue, -1)
  end
end
local trimmed_dlq = 0
if dlq_max > 0 then
  local dlen = redis.call('LLEN', KEYS[3])
  if dlen > dlq_max then
    trimmed_dlq = dlen - dlq_max
    redis.call('LTRIM', KEYS[3], dlen - dlq_max, -1)
  end
end
return {requeued, dead, trimmed_queue, trimmed_dlq}
"""

_ENQUEUE_LUA = """
-- KEYS[1]=queue, KEYS[2]=dlq; ARGV[1]=member, ARGV[2]=max_len, ARGV[3]=dlq_max
redis.call('RPUSH', KEYS[1], ARGV[1])
local max_len = tonumber(ARGV[2])
local trimmed = 0
if max_len > 0 then
  local len = redis.call('LLEN', KEYS[1])
  if len > max_len then
    trimmed = len - max_len
    redis.call('LTRIM', KEYS[1], trimmed, -1)
  end
end
return trimmed
"""

_DLQ_PUSH_LUA = """
-- KEYS[1]=dlq; ARGV[1]=entry, ARGV[2]=max_len
redis.call('RPUSH', KEYS[1], ARGV[1])
local max_len = tonumber(ARGV[2])
local trimmed = 0
if max_len > 0 then
  local len = redis.call('LLEN', KEYS[1])
  if len > max_len then
    trimmed = len - max_len
    redis.call('LTRIM', KEYS[1], trimmed, -1)
  end
end
return trimmed
"""

_RETRY_CLAIM_LUA = """
-- KEYS[1]=retry zset, KEYS[2]=dlq; ARGV[1]=now, ARGV[2]=limit, ARGV[3]=max_attempts, ARGV[4]=dlq_max
local members = redis.call('ZRANGEBYSCORE', KEYS[1], '-inf', ARGV[1], 'LIMIT', 0, tonumber(ARGV[2]))
local claimed = {}
local max_attempts = tonumber(ARGV[3])
local now = ARGV[1]
for _, member in ipairs(members) do
  if redis.call('ZREM', KEYS[1], member) == 1 then
    local ok, entry = pcall(cjson.decode, member)
    local attempts = 0
    if ok and type(entry) == 'table' then attempts = tonumber(entry['attempts'] or '0') end
    if max_attempts > 0 and attempts >= max_attempts then
      local dead = cjson.encode({entry=entry, dead_reason='max_attempts', failed_at=now})
      redis.call('RPUSH', KEYS[2], dead)
    else
      table.insert(claimed, member)
    end
  end
end
local dlq_max = tonumber(ARGV[4])
if dlq_max > 0 then
  local dlen = redis.call('LLEN', KEYS[2])
  if dlen > dlq_max then redis.call('LTRIM', KEYS[2], dlen - dlq_max, -1) end
end
return claimed
"""


class RedisWebhookQueue:
    """Operações atômicas da fila durável por app."""

    def __init__(
        self,
        client: Any,
        *,
        max_length: int = 1000,
        dlq_max_length: int = 1000,
        max_age_seconds: float = 86400.0,
        lease_ttl_seconds: float = 30.0,
        consumer_ttl_seconds: float = 30.0,
        max_attempts: int = 8,
        now_factory=lambda: time.time(),
    ) -> None:
        if client is None:
            raise ValueError(
                "cliente Redis obrigatório para a fila de webhooks"
            )
        self._client = client
        self._max_length = max(int(max_length), 1)
        self._dlq_max = max(int(dlq_max_length), 1)
        self._max_age = max(float(max_age_seconds), 0.0)
        self._lease_ttl = max(float(lease_ttl_seconds), 0.1)
        self._consumer_ttl = max(float(consumer_ttl_seconds), 0.1)
        self._max_attempts = max(int(max_attempts), 1)
        self._now = now_factory
        self._emitter = EmfEmitter(SERVICE_TELEMETRY_EDGE)

    def _emit_for(self, app_id: str, name: str, value: float) -> None:
        self._emitter.with_context(app_id=app_id).emit_metric(
            name, value, "Count"
        )

    @property
    def client(self) -> Any:
        return self._client

    def _now_ts(self) -> float:
        return float(self._now())

    def _attempts_ttl_ms(self) -> int:
        if self._max_age > 0:
            return max(int(self._max_age * 1000), 1000)
        return max(int(self._lease_ttl * 1000 * 100), 1000)

    async def enqueue(self, envelope: QueueEnvelope) -> int:
        member = envelope.to_json()
        trimmed = int(
            await self._client.eval(
                _ENQUEUE_LUA,
                2,
                queue_key(envelope.app_id),
                dlq_key(envelope.app_id),
                member,
                str(self._max_length),
                str(self._dlq_max),
            )
        )
        METRICS.enqueued += 1
        self._emit_for(envelope.app_id, METRIC_WEBHOOK_QUEUE_ENQUEUED, 1)
        if trimmed > 0:
            METRICS.trimmed += trimmed
            self._emit_for(
                envelope.app_id, METRIC_WEBHOOK_QUEUE_TRIMMED, trimmed
            )
            logger.warning(
                "fila de webhook truncada app_id=%s descartados=%s max=%s",
                envelope.app_id,
                trimmed,
                self._max_length,
            )
        return trimmed

    async def register_consumer(self, app_id: str, consumer_id: str) -> None:
        await self._client.hset(
            consumers_key(app_id), consumer_id, self._now_ts()
        )

    async def heartbeat(self, app_id: str, consumer_id: str) -> None:
        await self.register_consumer(app_id, consumer_id)

    async def unregister_consumer(self, app_id: str, consumer_id: str) -> None:
        await self._client.hdel(consumers_key(app_id), consumer_id)

    async def claim(
        self, app_id: str, consumer_id: str, token: str
    ) -> QueueEnvelope | None:
        now = self._now_ts()
        result = await self._client.eval(
            _CLAIM_LUA,
            5,
            queue_key(app_id),
            processing_key(app_id, consumer_id),
            lease_prefix(app_id),
            dlq_key(app_id),
            attempts_prefix(app_id),
            str(now),
            str(self._max_age),
            str(self._lease_ttl),
            token,
            consumer_id,
            str(self._dlq_max),
            str(self._attempts_ttl_ms()),
        )
        if result is None:
            return None
        if result == "INVALID":
            logger.warning("item inválido removido da fila app_id=%s", app_id)
            return None
        if result == EXPIRED_SENTINEL:
            METRICS.expired += 1
            METRICS.dead_lettered += 1
            logger.warning(
                "webhook expirado movido para DLQ app_id=%s max_age=%s",
                app_id,
                self._max_age,
            )
            return None
        raw = result.decode("utf-8") if isinstance(result, bytes) else result
        return QueueEnvelope.from_json(raw)

    async def ack(
        self, app_id: str, consumer_id: str, delivery_id: str, token: str
    ) -> bool:
        result = int(
            await self._client.eval(
                _ACK_LUA,
                3,
                processing_key(app_id, consumer_id),
                lease_key(app_id, delivery_id),
                attempts_key(app_id, delivery_id),
                token,
                delivery_id,
            )
        )
        if result:
            METRICS.acked += 1
        return bool(result)

    async def extend_lease(
        self, app_id: str, delivery_id: str, token: str
    ) -> bool:
        expires = self._now_ts() + self._lease_ttl
        result = int(
            await self._client.eval(
                _EXTEND_LUA,
                1,
                lease_key(app_id, delivery_id),
                token,
                str(expires),
                str(int(self._lease_ttl * 1000)),
            )
        )
        return bool(result)

    async def lease_info(
        self, app_id: str, delivery_id: str
    ) -> dict[str, str]:
        return await self._client.hgetall(lease_key(app_id, delivery_id))

    async def reap(
        self, app_id: str, consumer_id: str | None = None
    ) -> tuple[int, int]:
        """Reencaminha leases vencidos; nunca toca lease renovada."""
        keys = (
            processing_key(app_id, consumer_id or ""),
            queue_key(app_id),
            dlq_key(app_id),
            lease_prefix(app_id),
            attempts_prefix(app_id),
        )
        result = await self._client.eval(
            _REAP_LUA,
            5,
            *keys,
            str(self._now_ts()),
            str(self._max_attempts),
            str(self._dlq_max),
            str(self._max_length),
            str(int(self._lease_ttl * 1000)),
            str(self._attempts_ttl_ms()),
        )
        requeued_i = int(result[0])
        dead_i = int(result[1])
        trimmed_queue = int(result[2]) if len(result) > 2 else 0
        trimmed_dlq = int(result[3]) if len(result) > 3 else 0
        METRICS.reclaimed += requeued_i
        METRICS.dead_lettered += dead_i
        trimmed = trimmed_queue + trimmed_dlq
        if trimmed:
            METRICS.trimmed += trimmed
            self._emit_for(app_id, METRIC_WEBHOOK_QUEUE_TRIMMED, trimmed)
            logger.warning(
                "reaper de webhooks truncou entradas app_id=%s "
                "fila=%s dlq=%s",
                app_id,
                trimmed_queue,
                trimmed_dlq,
            )
        if dead_i:
            logger.warning(
                "webhooks esgotaram tentativas movidos para DLQ app_id=%s "
                "quantidade=%s",
                app_id,
                dead_i,
            )
        return requeued_i, dead_i

    async def reap_all(self, app_id: str) -> tuple[int, int]:
        """Reaper varre todas as listas processing da app e GC consumidores."""
        total_requeued = 0
        total_dead = 0
        consumers_raw = await self._client.hgetall(consumers_key(app_id))
        now = self._now_ts()
        dead_consumers: list[str] = []
        for raw_id, raw_hb in consumers_raw.items():
            cid = raw_id.decode() if isinstance(raw_id, bytes) else raw_id
            hb_s = raw_hb.decode() if isinstance(raw_hb, bytes) else raw_hb
            try:
                hb = float(hb_s)
            except (TypeError, ValueError):
                hb = 0.0
            if now - hb > self._consumer_ttl:
                dead_consumers.append(cid)

        prefix = processing_prefix(app_id)
        processing_consumers: set[str] = set()
        async for key in self._client.scan_iter(match=f"{prefix}*", count=100):
            k = key.decode() if isinstance(key, bytes) else key
            processing_consumers.add(k.removeprefix(prefix))

        # Reaper varre todas as listas processing da app (inclusive consumers
        # vivos): só leases vencidos/ausentes são recolocados; lease renovado
        # ou em voo permanece intacto.
        for cid in processing_consumers:
            r, d = await self.reap(app_id, cid)
            total_requeued += r
            total_dead += d

        for cid in dead_consumers:
            await self.unregister_consumer(app_id, cid)
            METRICS.consumers_gc += 1
            logger.warning(
                "consumer de webhook morto coletado app_id=%s consumer=%s",
                app_id,
                cid,
            )

        for cid in processing_consumers:
            # Só remove lista vazia; leases em voo não são apagadas.
            if int(await self._client.llen(processing_key(app_id, cid))) == 0:
                await self._client.delete(processing_key(app_id, cid))
        return total_requeued, total_dead

    async def push_dlq(
        self,
        app_id: str,
        envelope: dict[str, Any],
        reason: str,
    ) -> int:
        entry = {
            **envelope,
            "dead_reason": reason,
            "failed_at": self._now_ts(),
        }
        trimmed = int(
            await self._client.eval(
                _DLQ_PUSH_LUA,
                1,
                dlq_key(app_id),
                json.dumps(entry, separators=(",", ":"), default=str),
                str(self._dlq_max),
            )
        )
        METRICS.dead_lettered += 1
        if trimmed > 0:
            METRICS.trimmed += trimmed
            self._emit_for(app_id, METRIC_WEBHOOK_QUEUE_TRIMMED, trimmed)
            logger.warning(
                "DLQ de webhook truncada app_id=%s descartados=%s",
                app_id,
                trimmed,
            )
        return trimmed

    async def dlq_entries(self, app_id: str) -> list[dict[str, Any]]:
        raw_items = await self._client.lrange(dlq_key(app_id), 0, -1)
        entries: list[dict[str, Any]] = []
        for raw in raw_items:
            text = raw.decode() if isinstance(raw, bytes) else raw
            try:
                entries.append(json.loads(text))
            except ValueError:
                logger.warning("entrada inválida na DLQ app_id=%s", app_id)
        return entries


def process_dlq_entry(entry: Any) -> str:
    return json.dumps(entry, separators=(",", ":"), default=str)


def decode_envelope(raw: Any) -> QueueEnvelope:
    text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
    return QueueEnvelope.from_json(text)


def utc_timestamp(value: datetime | None = None) -> float:
    return (value or datetime.now(timezone.utc)).timestamp()
