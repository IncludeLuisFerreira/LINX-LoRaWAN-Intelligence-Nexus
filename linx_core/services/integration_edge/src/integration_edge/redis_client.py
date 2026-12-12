"""Cliente Redis compartilhado do edge (#367).

Cache de credenciais e rate limit usam o mesmo Redis dedicado
(``EXT_REDIS_URL``). Em testes a URL aponta para um banco isolado.
"""

from __future__ import annotations

from functools import lru_cache

import redis

from integration_edge.config import settings


@lru_cache(maxsize=1)
def get_redis() -> redis.Redis:
    return redis.Redis.from_url(
        settings.ext_redis_url,
        decode_responses=True,
        socket_connect_timeout=2,
        socket_timeout=2,
    )
