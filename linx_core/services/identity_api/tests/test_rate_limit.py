import logging

from fastapi import FastAPI
from fastapi.testclient import TestClient
from linx_shared.db.base import get_db
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address

from identity_api.main import app
from identity_api.rate_limit import IdentityRateLimitMiddleware

client = TestClient(app)
REFRESH_URL = "/api/v1/auth/refresh"


class _OkSession:
    def execute(self, *args, **kwargs):
        return None


def test_global_limit_returns_429_after_100_requests(rate_limiter_enabled):
    for _ in range(100):
        response = client.post(REFRESH_URL)
        assert response.status_code == 401

    response = client.post(REFRESH_URL)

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


def test_storage_failure_is_swallowed(caplog):
    caplog.set_level(logging.ERROR)
    # A suíte de migrations usa fileConfig(), que desabilita loggers já
    # existentes; reabilitar o logger do slowapi isola este teste da ordem.
    slowapi_logger = logging.getLogger("slowapi")
    was_disabled = slowapi_logger.disabled
    slowapi_logger.disabled = False
    try:
        failing_limiter = Limiter(
            key_func=get_remote_address,
            default_limits=["1/minute"],
            storage_uri="redis://127.0.0.1:1/0",
            headers_enabled=True,
            swallow_errors=True,
        )
        failing_app = FastAPI()
        failing_app.state.limiter = failing_limiter
        failing_app.add_exception_handler(
            RateLimitExceeded, _rate_limit_exceeded_handler
        )
        failing_app.add_middleware(IdentityRateLimitMiddleware)

        @failing_app.get("/ping")
        def ping():
            return {"ok": True}

        response = TestClient(failing_app).get("/ping")

        assert response.status_code == 200
        assert response.json() == {"ok": True}
        assert "Failed to rate limit" in caplog.text
    finally:
        slowapi_logger.disabled = was_disabled
