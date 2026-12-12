import pytest
import redis
from fastapi import HTTPException

from integration_edge.rate_limit import (
    RateLimiter,
    parse_quota,
    rate_limit,
)

CREDENTIAL_A = "11111111-1111-1111-1111-111111111111"
CREDENTIAL_B = "22222222-2222-2222-2222-222222222222"


def test_parse_quota():
    assert parse_quota("60/minute") == (60, 60)
    assert parse_quota("10/second") == (10, 1)
    assert parse_quota("1000/hour") == (1000, 3600)


def test_under_limit_passes(redis_client):
    limiter = RateLimiter(client=redis_client, limit=2, window_seconds=60)
    first = rate_limit(CREDENTIAL_A, limiter=limiter)
    second = rate_limit(CREDENTIAL_A, limiter=limiter)

    assert first.allowed and second.allowed
    assert first.remaining == 1
    assert second.remaining == 0
    assert first.limit == 2


def test_over_limit_429_with_headers(redis_client):
    limiter = RateLimiter(client=redis_client, limit=1, window_seconds=60)
    rate_limit(CREDENTIAL_A, limiter=limiter)

    with pytest.raises(HTTPException) as exc:
        rate_limit(CREDENTIAL_A, limiter=limiter)

    assert exc.value.status_code == 429
    headers = exc.value.headers
    assert headers["X-RateLimit-Limit"] == "1"
    assert headers["X-RateLimit-Remaining"] == "0"
    assert int(headers["X-RateLimit-Reset"]) >= 1
    assert int(headers["Retry-After"]) >= 1


def test_counters_per_credential(redis_client):
    limiter = RateLimiter(client=redis_client, limit=1, window_seconds=60)
    rate_limit(CREDENTIAL_A, limiter=limiter)

    with pytest.raises(HTTPException):
        rate_limit(CREDENTIAL_A, limiter=limiter)

    # Outra credencial possui contador independente.
    result = rate_limit(CREDENTIAL_B, limiter=limiter)
    assert result.allowed
    assert result.remaining == 0


class _BrokenRedis:
    def eval(self, *args, **kwargs):
        raise redis.ConnectionError("down")


def test_redis_down_503_when_fail_closed():
    limiter = RateLimiter(
        client=_BrokenRedis(), limit=10, window_seconds=60, fail_open=False
    )
    with pytest.raises(HTTPException) as exc:
        rate_limit(CREDENTIAL_A, limiter=limiter)
    assert exc.value.status_code == 503


def test_redis_down_fail_open_allows():
    limiter = RateLimiter(
        client=_BrokenRedis(), limit=10, window_seconds=60, fail_open=True
    )
    result = rate_limit(CREDENTIAL_A, limiter=limiter)
    assert result.allowed
    assert result.limit == 10
