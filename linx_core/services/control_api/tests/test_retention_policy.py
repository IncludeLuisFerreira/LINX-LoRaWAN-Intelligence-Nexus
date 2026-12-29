"""Contrato de plano de retenção no control_api (#449)."""

from __future__ import annotations

from uuid import uuid4

from fastapi.testclient import TestClient
from linx_shared.models.application import Application
from linx_shared.models.tenant import Tenant
from linx_shared.security.secrets import derive_app_service_token

from control_api.config import settings
from control_api.dependencies import get_chirpstack_client
from control_api.main import app
from tests.fakes import FakeChirpStackClient

SERVICE_TOKEN = "test-service-token-0123456789abcdef"
client = TestClient(app, headers={"X-Service-Token": SERVICE_TOKEN})
anonymous = TestClient(app)


def _edge_headers(app_id) -> dict[str, str]:
    return {
        "X-Edge-Service-Token": derive_app_service_token(
            str(app_id), settings.app_service_token_pepper
        ),
        "X-Linx-App-Id": str(app_id),
    }


def _tenant_app(db_session, *, tags=None):
    tenant = Tenant(
        id=uuid4(),
        name=f"Tenant {uuid4().hex[:6]}",
        tags=tags or {},
    )
    application = Application(
        id=uuid4(),
        tenant_id=tenant.id,
        name="App",
        description="",
    )
    db_session.add_all([tenant, application])
    db_session.commit()
    return tenant, application


def _url(app_id) -> str:
    return f"/internal/v1/applications/{app_id}/retention-policy"


def test_sync_returns_whitelisted_plan_from_tenant_tags(db_session):
    _, application = _tenant_app(db_session, tags={"plan": "pro"})

    response = client.get(
        _url(application.id), headers=_edge_headers(application.id)
    )

    assert response.status_code == 200
    assert response.json() == {"plan": "pro"}


def test_sync_unknown_or_missing_plan_returns_null_fallback(db_session):
    _, missing = _tenant_app(db_session, tags={})
    _, unknown = _tenant_app(db_session, tags={"plan": "enterprise"})

    assert client.get(
        _url(missing.id), headers=_edge_headers(missing.id)
    ).json() == {"plan": None}
    assert client.get(
        _url(unknown.id), headers=_edge_headers(unknown.id)
    ).json() == {"plan": None}


def test_sync_scoped_to_caller_app_and_requires_service_token(db_session):
    _, application = _tenant_app(db_session, tags={"plan": "standard"})
    _, other = _tenant_app(db_session, tags={"plan": "pro"})

    wrong_app = client.get(
        _url(application.id), headers=_edge_headers(other.id)
    )
    assert wrong_app.status_code == 404

    no_token = anonymous.get(
        _url(application.id), headers={"X-Linx-App-Id": str(application.id)}
    )
    assert no_token.status_code == 401

    unknown = client.get(_url(uuid4()), headers=_edge_headers(uuid4()))
    # Header precisa coincidir com o path; app aleatório não vaza.
    assert unknown.status_code == 404


def test_update_tenant_changes_plan_tag(db_session, monkeypatch):
    fake_chirpstack = FakeChirpStackClient()

    def override():
        return fake_chirpstack

    app.dependency_overrides[get_chirpstack_client] = override
    # Garante que o teste enxerga o db_session isolado.
    from linx_shared.db.base import get_db

    def override_db():
        yield db_session

    app.dependency_overrides[get_db] = override_db
    try:
        tenant, application = _tenant_app(db_session, tags={"region": "br"})
        response = client.patch(
            f"/api/v1/tenant/{tenant.id}",
            json={"tags": {"region": "br", "plan": "standard"}},
        )
        assert response.status_code == 200, response.text
        assert response.json()["tags"]["plan"] == "standard"

        synced = client.get(
            _url(application.id), headers=_edge_headers(application.id)
        )
        assert synced.json() == {"plan": "standard"}
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_chirpstack_client, None)
