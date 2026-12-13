"""Fluxo de ticket efêmero do stream SSE (#367).

O browser não envia ``Authorization``: obtém um ticket via
``POST /stream/tickets`` (autenticado pela API key no edge) e abre o SSE com
``?ticket=``. O ticket é validado pelo ``telemetry_edge``; a API key nunca
aparece na query string.
"""

from fastapi.testclient import TestClient
from helpers import (
    APP_A,
    FakeResponse,
    FakeUpstreamClient,
    new_key_and_credential,
)

from integration_edge.main import app

SSE_HEADERS = {"content-type": "text/event-stream; charset=utf-8"}
TICKET = "eyJhbGciOiJIUzI1NiJ9.ephemeral.signature"


def test_ticket_issue_routes_to_telemetry_edge(redis_client):
    key, cred = new_key_and_credential(redis_client, scopes=["telemetry:read"])
    fake = FakeUpstreamClient(
        FakeResponse(
            status_code=200,
            headers={"content-type": "application/json"},
            chunks=[b'{"ticket": "abc", "expires_in": 60}'],
        )
    )
    app.state.http_client = fake
    try:
        with TestClient(app) as client:
            response = client.post(
                f"/api/v1/ext/v1/apps/{APP_A}/stream/tickets",
                headers={"Authorization": f"Bearer {key}"},
            )
    finally:
        app.state.http_client = None

    assert response.status_code == 200
    assert response.json() == {"ticket": "abc", "expires_in": 60}
    upstream = fake.requests[0]
    assert upstream.method == "POST"
    assert str(upstream.url) == (
        f"http://telemetry-edge.test/internal/v1/apps/{APP_A}/stream/tickets"
    )
    # O edge autenticou e injetou a identidade interna confiável.
    assert upstream.headers["X-Edge-Service-Token"]
    assert upstream.headers["X-Linx-Credential-Id"] == cred["credential_id"]
    assert upstream.headers["X-Linx-App-Id"] == APP_A
    # Ticket issuance continua sob rate limit do edge.
    assert response.headers["X-RateLimit-Limit"] == "60"


def test_ticket_issue_requires_scope(redis_client):
    key, _ = new_key_and_credential(redis_client, scopes=["apps:read"])
    fake = FakeUpstreamClient()
    app.state.http_client = fake
    try:
        with TestClient(app) as client:
            response = client.post(
                f"/api/v1/ext/v1/apps/{APP_A}/stream/tickets",
                headers={"Authorization": f"Bearer {key}"},
            )
    finally:
        app.state.http_client = None

    assert response.status_code == 403
    assert fake.requests == []


def test_ticket_issue_divergent_app_404(redis_client):
    from helpers import APP_B

    key, _ = new_key_and_credential(
        redis_client, app_id=APP_A, scopes=["telemetry:read"]
    )
    fake = FakeUpstreamClient()
    app.state.http_client = fake
    try:
        with TestClient(app) as client:
            response = client.post(
                f"/api/v1/ext/v1/apps/{APP_B}/stream/tickets",
                headers={"Authorization": f"Bearer {key}"},
            )
    finally:
        app.state.http_client = None

    assert response.status_code == 404
    assert fake.requests == []


def test_stream_accepts_ticket_without_authorization(redis_client):
    fake = FakeUpstreamClient(
        FakeResponse(
            status_code=200,
            headers=SSE_HEADERS,
            chunks=[b"id: 1\nevent: up\ndata: {}\n\n"],
        )
    )
    app.state.http_client = fake
    try:
        with TestClient(app) as client:
            response = client.get(
                f"/api/v1/ext/v1/apps/{APP_A}/stream?ticket={TICKET}",
                # Sem Authorization: é o caso do browser.
            )
    finally:
        app.state.http_client = None

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    upstream = fake.requests[0]
    assert str(upstream.url) == (
        f"http://telemetry-edge.test/internal/v1/apps/{APP_A}/stream"
        f"?ticket={TICKET}"
    )
    assert fake.stream_flags[-1] is True
    # O edge não forjou identidade interna: só o ticket autentica.
    assert "X-Edge-Service-Token" not in upstream.headers
    assert "X-Linx-App-Id" not in upstream.headers
    # E o ticket nunca vira header Authorization.
    assert "authorization" not in upstream.headers


def test_stream_ticket_flow_drops_spoofed_edge_headers(redis_client):
    fake = FakeUpstreamClient(
        FakeResponse(
            status_code=200, headers=SSE_HEADERS, chunks=[b": ping\n\n"]
        )
    )
    app.state.http_client = fake
    try:
        with TestClient(app) as client:
            client.get(
                f"/api/v1/ext/v1/apps/{APP_A}/stream?ticket={TICKET}",
                headers={
                    "X-Edge-Service-Token": "spoofed",
                    "X-Linx-App-Id": "spoofed",
                },
            )
    finally:
        app.state.http_client = None

    upstream = fake.requests[0]
    assert "X-Edge-Service-Token" not in upstream.headers
    assert "X-Linx-App-Id" not in upstream.headers


def test_stream_bearer_still_uses_edge_auth(redis_client):
    key, cred = new_key_and_credential(redis_client, scopes=["telemetry:read"])
    fake = FakeUpstreamClient(
        FakeResponse(
            status_code=200, headers=SSE_HEADERS, chunks=[b": ping\n\n"]
        )
    )
    app.state.http_client = fake
    try:
        with TestClient(app) as client:
            response = client.get(
                f"/api/v1/ext/v1/apps/{APP_A}/stream",
                headers={"Authorization": f"Bearer {key}"},
            )
    finally:
        app.state.http_client = None

    assert response.status_code == 200
    upstream = fake.requests[0]
    assert upstream.headers["X-Edge-Service-Token"]
    assert upstream.headers["X-Linx-Credential-Id"] == cred["credential_id"]
    assert upstream.headers["X-Linx-App-Id"] == APP_A
    assert response.headers["X-RateLimit-Limit"] == "60"


def test_stream_without_ticket_or_key_401(redis_client):
    fake = FakeUpstreamClient()
    app.state.http_client = fake
    try:
        with TestClient(app) as client:
            response = client.get(f"/api/v1/ext/v1/apps/{APP_A}/stream")
    finally:
        app.state.http_client = None

    assert response.status_code == 401
    assert fake.requests == []


def test_api_key_never_accepted_in_query_string(redis_client):
    key, _ = new_key_and_credential(redis_client, scopes=["telemetry:read"])
    fake = FakeUpstreamClient()
    app.state.http_client = fake
    try:
        with TestClient(app) as client:
            response = client.get(
                f"/api/v1/ext/v1/apps/{APP_A}/stream?api_key={key}"
            )
    finally:
        app.state.http_client = None

    # Sem ticket a auth do edge é exigida (chave na query não vale).
    assert response.status_code == 401
    assert fake.requests == []


def test_external_rest_routes_still_control_api(redis_client):
    key, _ = new_key_and_credential(redis_client, scopes=["alerts:read"])
    fake = FakeUpstreamClient(
        FakeResponse(status_code=200, chunks=[b'{"alerts": []}'])
    )
    app.state.http_client = fake
    try:
        with TestClient(app) as client:
            response = client.get(
                f"/api/v1/ext/v1/apps/{APP_A}/alerts",
                headers={"Authorization": f"Bearer {key}"},
            )
    finally:
        app.state.http_client = None

    assert response.status_code == 200
    assert str(fake.requests[0].url) == (
        f"http://control-api.test/internal/v1/apps/{APP_A}/alerts"
    )
