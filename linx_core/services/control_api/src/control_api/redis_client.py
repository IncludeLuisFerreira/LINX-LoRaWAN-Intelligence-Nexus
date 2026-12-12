"""Cliente Redis do cache externo do control_api (#367).

O ``ext_redis_url`` aponta para o Redis dedicado do cache/rate-limit da API
externa. Em testes, ``EXT_REDIS_URL`` deve ser definido antes do import.
"""

from functools import lru_cache

import redis

from control_api.config import settings


@lru_cache(maxsize=1)
def get_redis() -> redis.Redis:
    """Devolve o cliente Redis compartilhado do cache externo."""
    return redis.Redis.from_url(settings.ext_redis_url, decode_responses=True)
