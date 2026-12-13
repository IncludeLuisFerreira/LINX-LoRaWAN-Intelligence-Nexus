"""Testes das rotas externas ``/api/v1/ext/v1`` (#375)."""

import uuid

import pytest
from chirpstack_api import api
from fastapi.testclient import TestClient
from linx_shared.models.api_request_log import ApiRequestLog
from linx_shared.models.application import Application
from linx_shared.models.tenant import Tenant

from control_api.dependencies import get_chirpstack_client
from control_api.main import app
from control_api.services.api_credential_service import ApiCredentialService
from tests.fakes import FakeChirpStackClient

PROFILE_ID = "11111111-1111-4111-8111-111111111111"
DEV_EUI = "1122334455667788"

client = TestClient(app)


@pytest.fixture
def application(db_session):
    tenant = Tenant(id=uuid.uuid4(), name="ACME")
    application = Application(
        id=uuid.uuid4(), tenant_id=tenant.id, name="Fábrica"
    )
    db_session.add_all([tenant, application])
    db_session.commit()
    return application


@pytest.fixture
def chirpstack():
    fake = FakeChirpStackClient()
    fake.profiles = [api.DeviceProfileListItem(id=PROFILE_ID, name="perfil")]

    def override() -> FakeChirpStackClient:
        return fake

    app.dependency_overrides[get_chirpstack_client] = override
    yield fake
    app.dependency_overrides.pop(get_chirpstack_client, None)


def _credential(db, application, scopes):
    credential, full_key = ApiCredentialService().create(
        db,
        application_id=application.id,
        name="Integração",
        scopes=list(scopes),
        expires_at=None,
        created_by=None,
    )
    return credential, {"Authorization": f"Bearer {full_key}"}


def test_app_divergent_404(db_session, application):
    credential, headers = _credential(
        db_session, application, ["apps:read"]
    )
    other = Application(
        id=uuid.uuid4(), tenant_id=application.tenant_id, name="Outra"
    )
    db_session.add(other)
    db_session.commit()

    response = client.get(
        f"/api/v1/ext/v1/apps/{other.id}", headers=headers
    )

    assert response.status_code == 404
    assert response.json() == {"detail": "Application not found!"}


def test_list_devices_requires_devices_read(db_session, application):
    _, headers = _credential(db_session, application, ["apps:read"])

    response = client.get(
        f"/api/v1/ext/v1/apps/{application.id}/devices", headers=headers
    )

    assert response.status_code == 403
    assert response.json() == {
        "detail": "Missing required scope: devices:read"
    }


def test_create_device_requires_devices_write(db_session, application):
    _, headers = _credential(db_session, application, ["devices:read"])

    response = client.post(
        f"/api/v1/ext/v1/apps/{application.id}/devices",
        headers=headers,
        json={
            "dev_eui": DEV_EUI,
            "join_eui": "0011223344556677",
            "app_key": "00112233445566778899aabbccddeeff",
            "device_profile_id": PROFILE_ID,
        },
    )

    assert response.status_code == 403
    assert response.json() == {
        "detail": "Missing required scope: devices:write"
    }


def test_downlink_requires_downlinks_write(db_session, application):
    _, headers = _credential(db_session, application, ["devices:read"])

    response = client.post(
        f"/api/v1/ext/v1/apps/{application.id}"
        f"/devices/{DEV_EUI}/downlinks",
        headers=headers,
        json={"data": "AQID", "f_port": 10},
    )

    assert response.status_code == 403
    assert response.json() == {
        "detail": "Missing required scope: downlinks:write"
    }


def test_request_logged_without_authorization_header(
    db_session, application
):
    credential, headers = _credential(
        db_session, application, ["devices:read"]
    )

    response = client.get(
        f"/api/v1/ext/v1/apps/{application.id}/devices"
        "?skip=0&limit=100",
        headers=headers,
    )
    assert response.status_code == 200, response.text

    rows = (
        db_session.query(ApiRequestLog)
        .filter(ApiRequestLog.credential_id == credential.id)
        .all()
    )
    assert len(rows) == 1
    row = rows[0]
    assert row.application_id == application.id
    assert row.method == "GET"
    assert row.path == f"/api/v1/ext/v1/apps/{application.id}/devices"
    assert "?" not in row.path
    assert row.status_code == 200
    for column in row.__table__.columns:
        value = str(getattr(row, column.name))
        assert "Authorization" not in value
        assert "linx_live_" not in value


def test_openapi_only_external_routes():
    response = client.get("/api/v1/ext/v1/openapi.json")

    assert response.status_code == 200, response.text
    schema = response.json()
    assert schema["paths"]
    for path in schema["paths"]:
        assert path.startswith("/api/v1/ext/v1/")
        assert "/internal/" not in path
