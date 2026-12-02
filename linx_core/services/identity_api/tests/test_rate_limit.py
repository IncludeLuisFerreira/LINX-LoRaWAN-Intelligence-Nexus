from fastapi.testclient import TestClient
from linx_shared.db.base import get_db

from identity_api.main import app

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
    assert response.json()["error"].startswith("Rate limit exceeded")


def test_health_is_exempt_from_global_limit(rate_limiter_enabled):
    app.dependency_overrides[get_db] = lambda: _OkSession()
    try:
        for _ in range(101):
            assert client.get("/health").status_code == 200
    finally:
        app.dependency_overrides.pop(get_db, None)
