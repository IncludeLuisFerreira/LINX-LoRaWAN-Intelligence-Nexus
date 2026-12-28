"""Clientes Redis do control_api.

- ``get_redis``: cache/rate-limit da API externa (``EXT_REDIS_URL``, DB 2).
- ``get_auth_redis``: estado de auth compartilhado com o identity_api
  (``AUTH_REDIS_URL``, DB 1) para versões/denylist (#446).
"""

from functools import lru_cache

import redis

from control_api.config import settings

AUTH_REDIS_SOCKET_TIMEOUT_SECONDS = 1.0


@lru_cache(maxsize=1)
def get_redis() -> redis.Redis:
    """Devolve o cliente Redis compartilhado do cache externo."""
    return redis.Redis.from_url(settings.ext_redis_url, decode_responses=True)


@lru_cache(maxsize=1)
def get_auth_redis() -> redis.Redis:
    """Cliente do Redis de auth (mesmo DB 1 do identity_api)."""
    return redis.Redis.from_url(
        settings.auth_redis_url,
        decode_responses=True,
        socket_connect_timeout=AUTH_REDIS_SOCKET_TIMEOUT_SECONDS,
        socket_timeout=AUTH_REDIS_SOCKET_TIMEOUT_SECONDS,
    )
