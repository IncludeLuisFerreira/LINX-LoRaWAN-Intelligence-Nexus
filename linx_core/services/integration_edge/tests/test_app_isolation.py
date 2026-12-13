from fastapi.testclient import TestClient
from helpers import APP_A, APP_B, FakeUpstreamClient, new_key_and_credential

from integration_edge.main import app


def test_divergent_app_404_no_forward(redis_client):
    # Chave da app A tentando acessar a app B.
    key, _ = new_key_and_credential(
        redis_client, app_id=APP_A, scopes=["apps:read"]
    )
    fake = FakeUpstreamClient()
    app.state.http_client = fake
    try:
        with TestClient(app) as client:
            response = client.get(
                f"/api/v1/ext/v1/apps/{APP_B}",
                headers={"Authorization": f"Bearer {key}"},
            )
    finally:
        app.state.http_client = None

    assert response.status_code == 404
    assert response.json() == {"detail": "Application not found!"}
    assert fake.requests == []


def test_same_app_uppercase_uuid_is_forwarded(redis_client):
    key, _ = new_key_and_credential(
        redis_client, app_id=APP_A, scopes=["apps:read"]
    )
    fake = FakeUpstreamClient()
    app.state.http_client = fake
    try:
        with TestClient(app) as client:
            response = client.get(
                f"/api/v1/ext/v1/apps/{APP_A.upper()}",
                headers={"Authorization": f"Bearer {key}"},
            )
    finally:
        app.state.http_client = None

    assert response.status_code == 200
    assert len(fake.requests) == 1


def test_missing_scope_403_no_forward(redis_client):
    key, _ = new_key_and_credential(redis_client, scopes=["apps:read"])
    fake = FakeUpstreamClient()
    app.state.http_client = fake
    try:
        with TestClient(app) as client:
            response = client.get(
                f"/api/v1/ext/v1/apps/{APP_A}/devices",
                headers={"Authorization": f"Bearer {key}"},
            )
    finally:
        app.state.http_client = None

    assert response.status_code == 403
    assert fake.requests == []


def test_missing_key_401_no_forward(redis_client):
    fake = FakeUpstreamClient()
    app.state.http_client = fake
    try:
        with TestClient(app) as client:
            response = client.get(f"/api/v1/ext/v1/apps/{APP_A}")
    finally:
        app.state.http_client = None

    assert response.status_code == 401
    assert fake.requests == []
