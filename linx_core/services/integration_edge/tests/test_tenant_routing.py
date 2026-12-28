"""Resolução da URL por tenant e roteamento do proxy de telemetria."""

from fastapi.testclient import TestClient
from helpers import (
    APP_A,
    APP_B,
    TenantRoutingClient,
    new_key_and_credential,
)
from linx_shared.security.secrets import derive_app_service_token

from integration_edge.config import settings
from integration_edge.main import app


def test_telemetry_proxy_uses_tenant_url_per_app(redis_client, monkeypatch):
    monkeypatch.setattr(settings, "telemetry_edge_url_fallback", "")
    key_a, _ = new_key_and_credential(
        redis_client, app_id=APP_A, scopes=["telemetry:read"]
    )
    key_b, _ = new_key_and_credential(
        redis_client, app_id=APP_B, scopes=["telemetry:read"]
    )
    fake = TenantRoutingClient(
        {
            APP_A: "http://edge-a.tenant.internal:8080",
            APP_B: "http://edge-b.tenant.internal:8080",
        }
    )
    app.state.http_client = fake
    try:
        with TestClient(app) as client:
            response_a = client.get(
                f"/api/v1/ext/v1/apps/{APP_A}/telemetry",
                headers={"Authorization": f"Bearer {key_a}"},
            )
            response_b = client.get(
                f"/api/v1/ext/v1/apps/{APP_B}/telemetry",
                headers={"Authorization": f"Bearer {key_b}"},
            )
    finally:
        app.state.http_client = None

    assert response_a.status_code == 200
    assert response_b.status_code == 200
    assert len(fake.lookups) == 2
    first_lookup, second_lookup = fake.lookups
    assert str(first_lookup.url) == (
        f"http://control-api.test/internal/v1/applications/"
        f"{APP_A}/telemetry-edge-url"
    )
    assert first_lookup.headers["X-Edge-Service-Token"] == (
        derive_app_service_token(APP_A, settings.app_service_token_pepper)
    )
    assert first_lookup.headers["X-Linx-App-Id"] == APP_A
    assert str(second_lookup.url) == (
        f"http://control-api.test/internal/v1/applications/"
        f"{APP_B}/telemetry-edge-url"
    )
    assert second_lookup.headers["X-Linx-App-Id"] == APP_B
    assert second_lookup.headers["X-Edge-Service-Token"] == (
        derive_app_service_token(APP_B, settings.app_service_token_pepper)
    )
    assert (
        second_lookup.headers["X-Edge-Service-Token"]
        != first_lookup.headers["X-Edge-Service-Token"]
    )

    assert str(fake.requests[0].url) == (
        "http://edge-a.tenant.internal:8080"
        f"/internal/v1/apps/{APP_A}/telemetry"
    )
    assert str(fake.requests[1].url) == (
        "http://edge-b.tenant.internal:8080"
        f"/internal/v1/apps/{APP_B}/telemetry"
    )


def test_stream_ticket_resolves_tenant_edge_without_auth(
    redis_client, monkeypatch
):
    monkeypatch.setattr(settings, "telemetry_edge_url_fallback", "")
    fake = TenantRoutingClient(
        {APP_A: "http://edge-a.tenant.internal:8080"},
        response=None,
    )
    app.state.http_client = fake
    try:
        with TestClient(app) as client:
            response = client.get(
                f"/api/v1/ext/v1/apps/{APP_A}/stream?ticket=opaque-ticket"
            )
    finally:
        app.state.http_client = None

    assert response.status_code == 200
    assert len(fake.lookups) == 1
    assert fake.lookups[0].headers["X-Linx-App-Id"] == APP_A
    assert str(fake.requests[0].url) == (
        f"http://edge-a.tenant.internal:8080/internal/v1/apps/{APP_A}/stream"
        "?ticket=opaque-ticket"
    )
    assert "X-Edge-Service-Token" not in fake.requests[0].headers


def test_tenant_url_resolution_failure_returns_503_no_forward(
    redis_client, monkeypatch
):
    monkeypatch.setattr(settings, "telemetry_edge_url_fallback", "")
    key, _ = new_key_and_credential(
        redis_client, app_id=APP_A, scopes=["telemetry:read"]
    )
    fake = TenantRoutingClient({}, lookup_status=503)
    app.state.http_client = fake
    try:
        with TestClient(app) as client:
            response = client.get(
                f"/api/v1/ext/v1/apps/{APP_A}/telemetry",
                headers={"Authorization": f"Bearer {key}"},
            )
    finally:
        app.state.http_client = None

    assert response.status_code == 503
    assert response.json() == {"detail": "Telemetry edge unavailable"}
    assert fake.requests == []
