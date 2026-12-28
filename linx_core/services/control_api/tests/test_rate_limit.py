"""Testes do rate limit por credencial (#375)."""

import pytest
import redis
from fastapi import HTTPException

from control_api.rate_limit import (
    RateLimiter,
    parse_quota,
    rate_limit,
    tenant_rate_limit,
)

CREDENTIAL_A = "11111111-1111-1111-1111-111111111111"
CREDENTIAL_B = "22222222-2222-2222-2222-222222222222"


@pytest.fixture
def redis_client():
    from control_api.redis_client import get_redis

    client = get_redis()
    client.flushdb()
    yield client
    client.flushdb()


def test_parse_quota():
    assert parse_quota("60/minute") == (60, 60)
    assert parse_quota("10/second") == (10, 1)
    assert parse_quota("1000/hour") == (1000, 3600)


def test_under_limit(redis_client):
    limiter = RateLimiter(client=redis_client, limit=2, window_seconds=60)
    first = rate_limit(CREDENTIAL_A, limiter=limiter)
    second = rate_limit(CREDENTIAL_A, limiter=limiter)

    assert first.allowed and second.allowed
    assert first.remaining == 1
    assert second.remaining == 0
    assert first.limit == 2


def test_over_limit_raises_429(redis_client):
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


class _BrokenRedis:
    def eval(self, *args, **kwargs):
        raise redis.ConnectionError("down")


def test_redis_down_fail_closed_503():
    limiter = RateLimiter(
        client=_BrokenRedis(), limit=10, window_seconds=60, fail_open=False
    )
    with pytest.raises(HTTPException) as exc:
        rate_limit(CREDENTIAL_A, limiter=limiter)
    assert exc.value.status_code == 503


def test_fail_open_allows_and_is_audited(caplog):
    from linx_shared.auth_revocation import (
        get_auth_metric,
        reset_auth_metrics,
    )

    reset_auth_metrics()
    limiter = RateLimiter(
        client=_BrokenRedis(), limit=10, window_seconds=60, fail_open=True
    )
    with caplog.at_level("WARNING"):
        result = rate_limit(CREDENTIAL_A, limiter=limiter)
    assert result.allowed
    assert result.limit == 10
    assert "rate_limit.fail_open" in caplog.text
    assert get_auth_metric("rate_limit_fail_open") == 1


def test_tenant_rate_limit_uses_tenant_namespace(redis_client):
    limiter = RateLimiter(
        client=redis_client,
        limit=1,
        window_seconds=60,
        key_template="tenant:rl:{identifier}",
    )
    tenant_a = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    tenant_b = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
    tenant_rate_limit(tenant_a, limiter=limiter)
    assert redis_client.exists(f"tenant:rl:{tenant_a}") == 1
    assert redis_client.exists(f"tenant:rl:{tenant_b}") == 0

    with pytest.raises(HTTPException) as exc:
        tenant_rate_limit(tenant_a, limiter=limiter)
    assert exc.value.status_code == 429
    assert int(exc.value.headers["Retry-After"]) >= 1

    # Outro tenant continua livre (namespace isolado).
    assert tenant_rate_limit(tenant_b, limiter=limiter).allowed


def test_tenant_rate_limit_fail_closed_and_fail_open():
    tenant_id = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
    closed = RateLimiter(
        client=_BrokenRedis(),
        limit=10,
        window_seconds=60,
        fail_open=False,
        key_template="tenant:rl:{identifier}",
    )
    with pytest.raises(HTTPException) as exc:
        tenant_rate_limit(tenant_id, limiter=closed)
    assert exc.value.status_code == 503

    opened = RateLimiter(
        client=_BrokenRedis(),
        limit=10,
        window_seconds=60,
        fail_open=True,
        key_template="tenant:rl:{identifier}",
    )
    assert tenant_rate_limit(tenant_id, limiter=opened).allowed


def test_redis_deployment_requires_noeviction():
    from pathlib import Path

    linx_core = Path(__file__).resolve().parents[3]
    repo = linx_core.parent
    paths = [
        linx_core / "docker-compose.yml",
        repo / "infra" / "docker-compose.yml",
        repo / "infra" / "docker-compose.base.yml",
        repo / "infra" / "kubernetes" / "base" / "redis.yaml",
    ]
    for path in paths:
        text = path.read_text()
        assert "maxmemory-policy" in text, path
        assert "noeviction" in text, path

    compose = (linx_core / "docker-compose.yml").read_text()
    assert "AUTH_REDIS_URL=redis://redis:6379/1" in compose
    helm = (
        repo / "infra" / "kubernetes" / "base" / "linx-config.yaml"
    ).read_text()
    assert (
        'AUTH_REDIS_URL: "redis://redis.linx.svc.cluster.local:6379/1"' in helm
    )
