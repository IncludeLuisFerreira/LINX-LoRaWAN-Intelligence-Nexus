import logging

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from linx_shared.auth_revocation import (
    get_auth_metric,
    reset_auth_metrics,
)
from linx_shared.db.base import get_db
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from identity_api.config import settings as identity_settings
from identity_api.main import app
from identity_api.rate_limit import (
    IdentityLimiter,
    IdentityRateLimitMiddleware,
    RateLimitUnavailable,
)

client = TestClient(app)
REFRESH_URL = "/api/v1/auth/refresh"
USER_URL = "/api/v1/user"
# O /refresh exige o header anti-CSRF (#297); aqui só exercitamos o limiter.
REFRESH_HEADERS = {"X-Requested-With": "XMLHttpRequest"}


class _OkSession:
    def execute(self, *args, **kwargs):
        return None


async def _client_ip(request: Request) -> PlainTextResponse:
    host = request.client.host if request.client else ""
    return PlainTextResponse(host)


_proxy_app = ProxyHeadersMiddleware(
    Starlette(routes=[Route("/", _client_ip)]),  # type: ignore[arg-type]
    trusted_hosts="10.0.0.0/8",
)


def test_trusted_proxy_uses_forwarded_client_ip():
    proxy_client = TestClient(_proxy_app, client=("10.1.2.3", 12345))

    response = proxy_client.get(
        "/", headers={"X-Forwarded-For": "203.0.113.9"}
    )

    assert response.text == "203.0.113.9"


def test_untrusted_peer_ignores_forwarded_ip():
    direct_client = TestClient(_proxy_app, client=("203.0.113.50", 12345))

    response = direct_client.get(
        "/", headers={"X-Forwarded-For": "198.51.100.7"}
    )

    assert response.text == "203.0.113.50"


def test_trusted_proxy_uses_rightmost_untrusted_forwarded_ip():
    proxy_client = TestClient(_proxy_app, client=("10.1.2.3", 12345))

    response = proxy_client.get(
        "/", headers={"X-Forwarded-For": "6.6.6.6, 203.0.113.9"}
    )

    # O 6.6.6.6 à esquerda foi forjado; o primeiro valor não confiável da
    # direita para a esquerda é o cliente real.
    assert response.text == "203.0.113.9"


def test_global_limit_bucket_is_shared_across_routes(rate_limiter_enabled):
    for _ in range(99):
        response = client.post(REFRESH_URL, headers=REFRESH_HEADERS)
        assert response.status_code == 401

    # Uma rota diferente consome o mesmo bucket global.
    response = client.get(USER_URL)
    assert response.status_code == 401

    response = client.post(REFRESH_URL, headers=REFRESH_HEADERS)
    assert response.status_code == 429


def test_limiter_configures_short_redis_timeouts():
    from identity_api.rate_limit import _STORAGE_OPTIONS, limiter

    assert _STORAGE_OPTIONS == {
        "socket_connect_timeout": 1.0,
        "socket_timeout": 1.0,
    }
    assert limiter._storage_options == _STORAGE_OPTIONS


def test_global_limit_returns_429_after_100_requests(rate_limiter_enabled):
    for _ in range(100):
        response = client.post(REFRESH_URL, headers=REFRESH_HEADERS)
        assert response.status_code == 401

    response = client.post(REFRESH_URL, headers=REFRESH_HEADERS)

    assert response.status_code == 429
    assert response.headers["Retry-After"].isdigit()
    assert response.headers["X-RateLimit-Limit"] == "100"
    assert "X-RateLimit-Remaining" in response.headers
    assert "X-RateLimit-Reset" in response.headers
    assert response.json()["error"].startswith("Rate limit exceeded")


def test_health_is_exempt_from_global_limit(rate_limiter_enabled):
    app.dependency_overrides[get_db] = lambda: _OkSession()
    try:
        for _ in range(101):
            assert client.get("/health").status_code == 200
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_health_head_is_exempt_from_global_limit(rate_limiter_enabled):
    app.dependency_overrides[get_db] = lambda: _OkSession()
    try:
        for _ in range(101):
            assert client.head("/health").status_code == 200
    finally:
        app.dependency_overrides.pop(get_db, None)


def _failing_rate_limit_app() -> FastAPI:
    failing_limiter = IdentityLimiter(
        key_func=get_remote_address,
        default_limits=["1/minute"],
        storage_uri="redis://127.0.0.1:1/0",
        headers_enabled=True,
        swallow_errors=False,
    )
    failing_app = FastAPI()
    failing_app.state.limiter = failing_limiter
    failing_app.add_exception_handler(
        RateLimitExceeded,
        _rate_limit_exceeded_handler,  # type: ignore[arg-type]
    )

    def unavailable(request: Request, exc: Exception) -> JSONResponse:
        return JSONResponse(
            status_code=503,
            content={"detail": "Rate limit unavailable"},
        )

    failing_app.add_exception_handler(RateLimitUnavailable, unavailable)
    failing_app.add_middleware(IdentityRateLimitMiddleware)

    @failing_app.get("/ping")
    def ping():
        return {"ok": True}

    return failing_app


def _enable_auth_loggers():
    names = ("identity_api.rate_limit", "linx_shared.auth_revocation")
    previous = {}
    for name in names:
        logger = logging.getLogger(name)
        previous[name] = logger.disabled
        logger.disabled = False
    return previous


def _restore_auth_loggers(previous):
    for name, disabled in previous.items():
        logging.getLogger(name).disabled = disabled


def test_storage_failure_returns_503_not_500(caplog, monkeypatch):
    monkeypatch.setattr(identity_settings, "rate_limit_fail_open", False)
    reset_auth_metrics()
    caplog.set_level(logging.ERROR)
    previous = _enable_auth_loggers()
    try:
        response = TestClient(_failing_rate_limit_app()).get("/ping")
    finally:
        _restore_auth_loggers(previous)

    assert response.status_code == 503
    assert response.json() == {"detail": "Rate limit unavailable"}
    assert "rate_limit.unavailable" in caplog.text
    assert get_auth_metric("rate_limit_unavailable") == 1


def test_storage_failure_fail_open_explicit_is_audited(caplog, monkeypatch):
    monkeypatch.setattr(identity_settings, "rate_limit_fail_open", True)
    reset_auth_metrics()
    caplog.set_level(logging.WARNING)
    previous = _enable_auth_loggers()
    try:
        response = TestClient(_failing_rate_limit_app()).get("/ping")
    finally:
        _restore_auth_loggers(previous)

    assert response.status_code == 200
    assert response.json() == {"ok": True}
    assert "rate_limit.fail_open" in caplog.text
    assert get_auth_metric("rate_limit_fail_open") == 1


def test_limiter_is_fail_closed_by_default():
    from identity_api.rate_limit import limiter

    assert limiter._swallow_errors is False


def test_redis_noeviction_policy_required():
    from linx_shared.auth_revocation import verify_redis_noeviction_policy

    class _Policy:
        def __init__(self, policy):
            self.policy = policy

        def config_get(self, name):
            return {"maxmemory-policy": self.policy}

    assert verify_redis_noeviction_policy(_Policy("noeviction")) == (
        "noeviction"
    )
    with pytest.raises(RuntimeError, match="noeviction"):
        verify_redis_noeviction_policy(_Policy("allkeys-lru"))
