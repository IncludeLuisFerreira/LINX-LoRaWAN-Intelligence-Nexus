from fastapi.testclient import TestClient

from integration_edge.main import app

from helpers import (
    APP_A,
    FakeResponse,
    FakeUpstreamClient,
    new_key_and_credential,
)


def test_proxy_injects_internal_headers(redis_client):
    key, cred = new_key_and_credential(redis_client, scopes=["devices:read"])
    fake = FakeUpstreamClient(
        FakeResponse(
            status_code=200,
            headers={"content-type": "application/json", "x-upstream": "yes"},
            chunks=[b'{"devices": []}'],
        )
    )
    app.state.http_client = fake
    try:
        with TestClient(app) as client:
            response = client.get(
                f"/api/v1/ext/v1/apps/{APP_A}/devices?limit=5",
                headers={
                    "Authorization": f"Bearer {key}",
                    "User-Agent": "integration-test/1.0",
                },
            )
    finally:
        app.state.http_client = None

    assert response.status_code == 200
    assert response.json() == {"devices": []}
    upstream = fake.requests[0]
    assert str(upstream.url) == (
        f"http://control-api.test/internal/v1/apps/{APP_A}/devices?limit=5"
    )
    assert upstream.headers["X-Edge-Service-Token"]
    assert upstream.headers["X-Linx-Credential-Id"] == cred["credential_id"]
    assert upstream.headers["X-Linx-App-Id"] == APP_A
    assert upstream.headers["X-Linx-Client-IP"] == "testclient"
    assert upstream.headers["X-Linx-Request-Id"]
    assert "authorization" not in upstream.headers
    assert upstream.headers["user-agent"] == "integration-test/1.0"


def test_proxy_spoofed_internal_headers_are_dropped(redis_client):
    key, _ = new_key_and_credential(redis_client, scopes=["apps:read"])
    fake = FakeUpstreamClient()
    app.state.http_client = fake
    try:
        with TestClient(app) as client:
            client.get(
                f"/api/v1/ext/v1/apps/{APP_A}",
                headers={
                    "Authorization": f"Bearer {key}",
                    "X-Edge-Service-Token": "spoofed",
                    "X-Linx-App-Id": "spoofed",
                },
            )
    finally:
        app.state.http_client = None

    upstream = fake.requests[0]
    assert upstream.headers["X-Edge-Service-Token"] != "spoofed"
    assert upstream.headers["X-Linx-App-Id"] == APP_A


def test_forwarded_client_ip_is_validated(redis_client):
    key, _ = new_key_and_credential(redis_client, scopes=["apps:read"])
    fake = FakeUpstreamClient()
    app.state.http_client = fake
    try:
        with TestClient(app) as client:
            client.get(
                f"/api/v1/ext/v1/apps/{APP_A}",
                headers={
                    "Authorization": f"Bearer {key}",
                    "X-Forwarded-For": "203.0.113.10, 10.0.0.1",
                },
            )
            from integration_edge.audit import audit_queue

            # A entrada é enfileirada no fim do request, antes do shutdown.
            assert len(audit_queue) == 1
            assert audit_queue._items[0]["client_ip"] == "203.0.113.10"
    finally:
        app.state.http_client = None

    assert fake.requests[0].headers["X-Linx-Client-IP"] == "203.0.113.10"


def test_upstream_failure_returns_502(redis_client):
    from helpers import FailingUpstreamClient

    key, _ = new_key_and_credential(redis_client, scopes=["apps:read"])
    fake = FailingUpstreamClient()
    app.state.http_client = fake
    try:
        with TestClient(app) as client:
            response = client.get(
                f"/api/v1/ext/v1/apps/{APP_A}",
                headers={"Authorization": f"Bearer {key}"},
            )
    finally:
        app.state.http_client = None

    assert response.status_code == 502


def test_rate_limit_headers_on_success(redis_client):
    key, _ = new_key_and_credential(redis_client, scopes=["apps:read"])
    app.state.http_client = FakeUpstreamClient()
    try:
        with TestClient(app) as client:
            response = client.get(
                f"/api/v1/ext/v1/apps/{APP_A}",
                headers={"Authorization": f"Bearer {key}"},
            )
    finally:
        app.state.http_client = None

    assert response.status_code == 200
    assert response.headers["X-RateLimit-Limit"] == "60"
    assert response.headers["X-RateLimit-Remaining"] == "59"
