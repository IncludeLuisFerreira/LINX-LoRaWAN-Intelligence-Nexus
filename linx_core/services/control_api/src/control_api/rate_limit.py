"""Rate limits do control_api: credencial externa (#375) e tenant (#444).

Janela deslizante atômica via o mesmo Lua no Redis, com namespaces
``ext:rl:{credential_id}`` e ``tenant:rl:{tenant_id}``.
Redis indisponível é **fail-closed** por padrão (``503``) para nunca liberar
tráfego sem limite; ``EXT_RATE_LIMIT_FAIL_OPEN=true`` permite operação
degradada e é uma decisão operacional explícita.
"""

from __future__ import annotations

import logging
import re
import time
import uuid
from dataclasses import dataclass

import redis
from fastapi import HTTPException, status
from linx_shared.auth_revocation import record_auth_metric

from control_api.config import settings
from control_api.redis_client import get_redis

logger = logging.getLogger(__name__)

RATE_LIMIT_KEY = "ext:rl:{identifier}"
TENANT_RATE_LIMIT_KEY = "tenant:rl:{identifier}"

# Janela deslizante: remove entradas antigas, conta e só registra se couber.
# Retorna {allowed, count, limit, reset_seconds}.
_SLIDING_WINDOW_SCRIPT = """
local key = KEYS[1]
local now = tonumber(ARGV[1])
local window = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local member = ARGV[4]

redis.call('ZREMRANGEBYSCORE', key, 0, now - window * 1000)
local count = redis.call('ZCARD', key)
local allowed = 0
if count < limit then
  redis.call('ZADD', key, now, member)
  count = count + 1
  allowed = 1
end
redis.call('PEXPIRE', key, window * 1000)

local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
local reset = window
if oldest[2] then
  reset = math.ceil(window - (now - tonumber(oldest[2])) / 1000)
  if reset < 1 then reset = 1 end
end
return {allowed, count, limit, reset}
"""

_QUOTA_PATTERN = re.compile(r"^\s*(\d+)\s*/\s*(second|minute|hour|day)\s*$")
_WINDOWS = {"second": 1, "minute": 60, "hour": 3600, "day": 86400}


@dataclass(frozen=True)
class RateLimitResult:
    limit: int
    remaining: int
    reset: int
    allowed: bool

    def headers(self) -> dict[str, str]:
        headers = {
            "X-RateLimit-Limit": str(self.limit),
            "X-RateLimit-Remaining": str(max(self.remaining, 0)),
            "X-RateLimit-Reset": str(self.reset),
        }
        if not self.allowed:
            headers["Retry-After"] = str(self.reset)
        return headers


def parse_quota(quota: str) -> tuple[int, int]:
    """Converte ``60/minute`` em ``(limite, janela_segundos)``."""
    match = _QUOTA_PATTERN.match(quota or "")
    if match is None:
        raise ValueError(f"invalid rate limit quota: {quota!r}")
    amount, unit = match.groups()
    limit = int(amount)
    if limit <= 0:
        raise ValueError("rate limit must be positive")
    return limit, _WINDOWS[unit]


class RateLimiter:
    def __init__(
        self,
        client=None,
        limit: int | None = None,
        window_seconds: int | None = None,
        fail_open: bool | None = None,
        key_template: str = RATE_LIMIT_KEY,
    ) -> None:
        if limit is None or window_seconds is None:
            parsed_limit, parsed_window = parse_quota(
                settings.ext_api_rate_limit_default
            )
            limit = limit if limit is not None else parsed_limit
            window_seconds = (
                window_seconds if window_seconds is not None else parsed_window
            )
        self._limit = limit
        self._window = window_seconds
        self._client = client
        self._key_template = key_template
        self._fail_open = (
            settings.ext_rate_limit_fail_open
            if fail_open is None
            else fail_open
        )

    @property
    def client(self):
        if self._client is None:
            self._client = get_redis()
        return self._client

    def check(self, identifier: str) -> RateLimitResult:
        key = self._key_template.format(identifier=identifier)
        now_ms = int(time.time() * 1000)
        member = f"{now_ms}-{uuid.uuid4()}"
        try:
            allowed, count, limit, reset = self.client.eval(
                _SLIDING_WINDOW_SCRIPT,
                1,
                key,
                now_ms,
                self._window,
                self._limit,
                member,
            )
        except redis.RedisError as exc:
            logger.warning(
                "rate limit redis unavailable: %s", type(exc).__name__
            )
            if self._fail_open:
                record_auth_metric(
                    "rate_limit_fail_open",
                    service="control_api",
                    reason="ext_rate_limit",
                )
                logger.warning(
                    "rate_limit.fail_open service=control_api "
                    "reason=ext_rate_limit error=%s",
                    type(exc).__name__,
                )
                return RateLimitResult(
                    limit=self._limit,
                    remaining=self._limit,
                    reset=self._window,
                    allowed=True,
                )
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Rate limit unavailable",
            ) from exc

        return RateLimitResult(
            limit=int(limit),
            remaining=max(int(limit) - int(count), 0),
            reset=int(reset),
            allowed=bool(int(allowed)),
        )


def rate_limit(
    credential_id: str, *, limiter: RateLimiter | None = None
) -> RateLimitResult:
    """Aplica o limite; ``429`` quando excedido, ``503`` se fail-closed."""
    result = (limiter or RateLimiter()).check(credential_id)
    if not result.allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded",
            headers=result.headers(),
        )
    return result


def tenant_rate_limit(
    tenant_id: str, *, limiter: RateLimiter | None = None
) -> RateLimitResult:
    """Rate limit por tenant no namespace ``tenant:rl:{tenant_id}``.

    Reutiliza janela/headers/fail-closed de ``rate_limit``; a decisão de
    fail-open continua sendo ``EXT_RATE_LIMIT_FAIL_OPEN``.
    """
    result = (
        limiter or RateLimiter(key_template=TENANT_RATE_LIMIT_KEY)
    ).check(str(tenant_id))
    if not result.allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded",
            headers=result.headers(),
        )
    return result
