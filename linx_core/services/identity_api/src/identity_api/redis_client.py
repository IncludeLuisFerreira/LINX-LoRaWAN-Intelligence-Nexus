from functools import lru_cache

from redis import Redis

from identity_api.config import settings

REDIS_SOCKET_TIMEOUT_SECONDS = 1.0


@lru_cache
def _build_redis() -> Redis:
    return Redis.from_url(
        settings.redis_url,
        decode_responses=True,
        socket_connect_timeout=REDIS_SOCKET_TIMEOUT_SECONDS,
        socket_timeout=REDIS_SOCKET_TIMEOUT_SECONDS,
    )


def get_redis() -> Redis:
    return _build_redis()


def close_redis() -> None:
    if _build_redis.cache_info().currsize:
        try:
            # `close()` é síncrono no redis-py 5.x; não usar `aclose()` aqui.
            _build_redis().close()
        finally:
            _build_redis.cache_clear()
