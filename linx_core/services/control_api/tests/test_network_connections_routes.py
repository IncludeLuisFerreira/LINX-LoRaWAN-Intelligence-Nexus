"""Testes das rotas JWT de network connections (#376)."""

import uuid
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from fastapi.testclient import TestClient
from linx_shared.auth import ACCESS_TOKEN_AUDIENCE, JWT_ISSUER
from linx_shared.models.application import Application
from linx_shared.models.network_connection import NetworkConnection
from linx_shared.models.tenant import Tenant
from linx_shared.schemas.network_connection import NetworkConnectionCreate
from linx_shared.security.secrets import INGEST_TOKEN_PREFIX

from control_api.main import app
from control_api.providers.base import ProviderValidationError
from control_api.services.network_connection_service import (
    InvalidProviderConfigError,
    NetworkConnectionService,
    get_network_connection_service,
)

client = TestClient(app)

TTN_CONFIG = {
    "base_url": "https://eu1.cloud.thethings.network",
    "api_key": "NNSXS.super-secret",
    "application_id": "my-ttn-app",
}


class NoopAdapter:
    def __init__(self) -> None:
        self.validated: list[NetworkConnection] = []
        self.configured: list[tuple[NetworkConnection, str]] = []
        self.deprovisioned: list[NetworkConnection] = []

    def validate_connection(self, connection: NetworkConnection) -> None:
        self.validated.append(connection)

    def configure_ingest(
        self, connection: NetworkConnection, ingest_token: str
    ) -> None:
        self.configured.append((connection, ingest_token))

    def deprovision_ingest(self, connection: NetworkConnection) -> None:
        self.deprovisioned.append(connection)


@pytest.fixture(autouse=True)
def fake_service():
    adapter = NoopAdapter()
    service = NetworkConnectionService(
        adapter_factory=lambda connection: adapter
    )
    app.dependency_overrides[get_network_connection_service] = lambda: service
    yield adapter
    app.dependency_overrides.pop(get_network_connection_service, None)


@pytest.fixture
def application(db_session):
    tenant = Tenant(id=uuid.uuid4(), name="ACME")
    application = Application(
        id=uuid.uuid4(), tenant_id=tenant.id, name="Fábrica"
    )
    db_session.add_all([tenant, application])
    db_session.commit()
    return application


def _jwt_headers(
    jwt_private_key: str,
    tenant_id,
    *,
    permissions: list[str] | None = None,
) -> dict[str, str]:
    now = datetime.now(timezone.utc)
    claims = {
        "sub": str(uuid.uuid4()),
        "type": "access",
        "is_admin": False,
        "permissions": (
            [f"tenant:{tenant_id}:admin"]
            if permissions is None
            else permissions
        ),
        "iss": JWT_ISSUER,
        "aud": ACCESS_TOKEN_AUDIENCE,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=5)).timestamp()),
    }
    token = jwt.encode(claims, jwt_private_key, algorithm="RS256")
    return {"Authorization": f"Bearer {token}"}


def _url(application) -> str:
    return (
        f"/api/v1/tenant/{application.tenant_id}/applications/"
        f"{application.id}/network-connections"
    )


def _payload(**overrides) -> dict:
    payload = {
        "name": "TTN Europa",
        "provider_type": "ttn",
        "is_default": True,
        "config": dict(TTN_CONFIG),
    }
    payload.update(overrides)
    return payload


def _create(application, jwt_private_key, **overrides) -> dict:
    response = client.post(
        _url(application),
        json=_payload(**overrides),
        headers=_jwt_headers(jwt_private_key, application.tenant_id),
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_create_returns_ingest_token_once(
    application, jwt_private_key, fake_service
):
    created = _create(application, jwt_private_key)

    assert created["ingest_token"].startswith(INGEST_TOKEN_PREFIX)
    assert created["name"] == "TTN Europa"
    assert created["is_default"] is True
    assert created["config"]["base_url"] == TTN_CONFIG["base_url"]
    assert created["config"]["api_key"] == "***"
    assert created["config"]["application_id"] == "my-ttn-app"
    assert len(fake_service.validated) == 1

    listing = client.get(
        _url(application),
        headers=_jwt_headers(jwt_private_key, application.tenant_id),
    )
    assert listing.status_code == 200, listing.text
    items = listing.json()
    assert len(items) == 1
    assert "ingest_token" not in items[0]
    assert created["ingest_token"] not in listing.text


def test_ciphertext_never_contains_plaintext(
    application, jwt_private_key, db_session
):
    _create(application, jwt_private_key)

    row = db_session.query(NetworkConnection).one()
    assert isinstance(row.config_encrypted, bytes)
    assert b"NNSXS.super-secret" not in row.config_encrypted


def test_list_masks_config(application, jwt_private_key):
    _create(application, jwt_private_key)

    listing = client.get(
        _url(application),
        headers=_jwt_headers(jwt_private_key, application.tenant_id),
    )

    assert listing.status_code == 200, listing.text
    assert listing.json()[0]["config"]["api_key"] == "***"


def test_create_invalid_provider_422(application, jwt_private_key):
    response = client.post(
        _url(application),
        json=_payload(provider_type="bogus"),
        headers=_jwt_headers(jwt_private_key, application.tenant_id),
    )

    assert response.status_code == 422


def test_create_invalid_config_422(application, jwt_private_key):
    response = client.post(
        _url(application),
        json=_payload(config={"base_url": TTN_CONFIG["base_url"]}),
        headers=_jwt_headers(jwt_private_key, application.tenant_id),
    )

    assert response.status_code == 422


def test_duplicate_name_returns_409(application, jwt_private_key):
    _create(application, jwt_private_key)

    response = client.post(
        _url(application),
        json=_payload(),
        headers=_jwt_headers(jwt_private_key, application.tenant_id),
    )

    assert response.status_code == 409, response.text
    assert "already exists" in response.json()["detail"]

    listing = client.get(
        _url(application),
        headers=_jwt_headers(jwt_private_key, application.tenant_id),
    )
    assert len(listing.json()) == 1


def test_member_cannot_create(application, jwt_private_key):
    response = client.post(
        _url(application),
        json=_payload(),
        headers=_jwt_headers(
            jwt_private_key,
            application.tenant_id,
            permissions=[f"tenant:{application.tenant_id}:read"],
        ),
    )

    assert response.status_code == 403


def test_delete(application, jwt_private_key):
    created = _create(application, jwt_private_key)

    response = client.delete(
        f"{_url(application)}/{created['id']}",
        headers=_jwt_headers(jwt_private_key, application.tenant_id),
    )

    assert response.status_code == 204
    listing = client.get(
        _url(application),
        headers=_jwt_headers(jwt_private_key, application.tenant_id),
    )
    assert listing.json() == []


def test_rotate_returns_new_token(application, jwt_private_key, db_session):
    created = _create(application, jwt_private_key)

    response = client.post(
        f"{_url(application)}/{created['id']}/rotate-ingest-token",
        headers=_jwt_headers(jwt_private_key, application.tenant_id),
    )

    assert response.status_code == 200, response.text
    rotated = response.json()
    assert rotated["ingest_token"].startswith(INGEST_TOKEN_PREFIX)
    assert rotated["ingest_token"] != created["ingest_token"]

    row = db_session.get(NetworkConnection, uuid.UUID(created["id"]))
    assert row is not None
    assert row.ingest_token_hash is not None


def test_default_unique_per_app(application, jwt_private_key):
    first = _create(application, jwt_private_key)
    second = _create(
        application, jwt_private_key, name="Segunda", is_default=True
    )

    listing = client.get(
        _url(application),
        headers=_jwt_headers(jwt_private_key, application.tenant_id),
    )
    by_id = {item["id"]: item for item in listing.json()}
    assert by_id[first["id"]]["is_default"] is False
    assert by_id[second["id"]]["is_default"] is True


def _service(adapter: NoopAdapter) -> NetworkConnectionService:
    return NetworkConnectionService(adapter_factory=lambda connection: adapter)


def _create_payload(name: str = "TTN Webhook") -> NetworkConnectionCreate:
    return NetworkConnectionCreate(
        name=name,
        provider_type="ttn",
        config=dict(TTN_CONFIG),
        is_default=True,
    )


def test_service_registers_webhook_on_create(application, db_session):
    adapter = NoopAdapter()
    service = _service(adapter)

    connection, token = service.create(
        db_session,
        tenant_id=application.tenant_id,
        app_id=application.id,
        payload=_create_payload(),
    )

    assert adapter.configured == [(connection, token)]


def test_service_aborts_when_webhook_fails(application, db_session):
    class FailingAdapter(NoopAdapter):
        def configure_ingest(self, connection, ingest_token):
            raise ProviderValidationError("webhook denied")

    service = _service(FailingAdapter())

    with pytest.raises(InvalidProviderConfigError):
        service.create(
            db_session,
            tenant_id=application.tenant_id,
            app_id=application.id,
            payload=_create_payload(),
        )

    assert (
        db_session.query(NetworkConnection)
        .filter(NetworkConnection.app_id == application.id)
        .count()
        == 0
    )


def test_service_rotate_updates_webhook_before_hash(application, db_session):
    adapter = NoopAdapter()
    service = _service(adapter)
    connection, first_token = service.create(
        db_session,
        tenant_id=application.tenant_id,
        app_id=application.id,
        payload=_create_payload(),
    )

    _, second_token = service.rotate_ingest_token(
        db_session, application.id, connection.id
    )

    assert second_token != first_token
    assert adapter.configured[-1] == (connection, second_token)


def test_service_delete_removes_webhook(application, db_session):
    adapter = NoopAdapter()
    service = _service(adapter)
    connection, _ = service.create(
        db_session,
        tenant_id=application.tenant_id,
        app_id=application.id,
        payload=_create_payload(),
    )

    service.delete(db_session, application.id, connection.id)

    assert adapter.deprovisioned == [connection]
