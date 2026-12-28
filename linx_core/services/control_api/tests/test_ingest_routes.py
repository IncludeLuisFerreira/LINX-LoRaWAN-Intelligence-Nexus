"""Testes da autenticação e da rota de ingestão canônica (#376)."""

import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from linx_shared.models.application import Application
from linx_shared.models.device import Device
from linx_shared.models.network_connection import NetworkConnection
from linx_shared.models.tenant import Tenant
from linx_shared.security.secrets import (
    generate_ingest_token,
    hash_ingest_token,
)

from control_api.auth import get_ingest_connection
from control_api.config import settings
from control_api.dependencies import get_canonical_publisher
from control_api.ingest.errors import NormalizationError
from control_api.ingest.normalizer import normalize
from control_api.main import app

DEV_EUI = "0102030405060708"
client = TestClient(app)


class FakePublisher:
    def __init__(self) -> None:
        self.events: list[Any] = []
        self.closed = False

    def publish(self, event) -> None:
        self.events.append(event)

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def publisher():
    fake = FakePublisher()

    def override():
        return fake

    app.dependency_overrides[get_canonical_publisher] = override
    yield fake
    app.dependency_overrides.pop(get_canonical_publisher, None)


@pytest.fixture
def context(db_session):
    tenant = Tenant(id=uuid.uuid4(), name="ACME")
    application = Application(
        id=uuid.uuid4(), tenant_id=tenant.id, name="Fábrica"
    )
    db_session.add_all([tenant, application])
    db_session.commit()

    token = generate_ingest_token()
    connection = NetworkConnection(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        app_id=application.id,
        name="TTN",
        provider_type="ttn",
        config_encrypted=None,
        ingest_token_hash=hash_ingest_token(token, settings.linx_key_pepper),
        is_default=True,
        status="active",
    )
    db_session.add(connection)
    db_session.commit()
    return SimpleNamespace(
        db=db_session,
        tenant=tenant,
        application=application,
        connection=connection,
        token=token,
    )


def _ttn_payload(dev_eui: str = DEV_EUI, app_id=None) -> dict:
    payload = {
        "end_device_ids": {
            "device_id": "sensor-1",
            "dev_eui": dev_eui,
        },
        "received_at": "2026-12-11T12:34:56.789Z",
        "uplink_message": {
            "frm_payload": "AQIDBA==",
            "decoded_payload": {"temperature": 21.5},
            "rx_metadata": [
                {
                    "gateway_ids": {"gateway_id": "gw-01"},
                    "rssi": -95,
                    "snr": 7.5,
                }
            ],
        },
    }
    if app_id is not None:
        payload["app_id"] = str(app_id)
    return payload


def _url(connection, provider_type: str = "ttn") -> str:
    return f"/api/v1/ingest/v1/{provider_type}/{connection.id}"


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_valid_token_returns_connection(context):
    connection = get_ingest_connection(
        connection_id=context.connection.id,
        authorization=f"Bearer {context.token}",
        db=context.db,
    )

    assert connection.id == context.connection.id


def _linked_device(context, connection, dev_eui: str = DEV_EUI) -> Device:
    return Device(
        dev_eui=dev_eui,
        app_id=context.application.id,
        device_profile_id=uuid.uuid4(),
        join_eui="0011223344556677",
        app_key=b"encrypted",
        network_connection_id=connection.id,
    )


def test_valid_ingest_publishes_one_event(context, publisher):
    context.db.add(_linked_device(context, context.connection))
    context.db.commit()

    response = client.post(
        _url(context.connection),
        json=_ttn_payload(),
        headers=_auth(context.token),
    )

    assert response.status_code == 202, response.text
    body = response.json()
    assert body["accepted"] is True
    assert body["event_id"]
    assert len(publisher.events) == 1

    event = publisher.events[0]
    assert event.provider == "ttn"
    assert event.dev_eui == DEV_EUI
    assert event.app_id == context.application.id
    assert event.network_connection_id == context.connection.id
    serialized = event.model_dump_json()
    assert "uplink_message" not in serialized
    assert "rx_metadata" not in serialized


def test_ingest_normalizes_uppercase_dev_eui(context, publisher):
    context.db.add(_linked_device(context, context.connection))
    context.db.commit()

    response = client.post(
        _url(context.connection),
        json=_ttn_payload(dev_eui=DEV_EUI.upper()),
        headers=_auth(context.token),
    )

    assert response.status_code == 202, response.text
    assert len(publisher.events) == 1
    assert publisher.events[0].dev_eui == DEV_EUI


def test_invalid_token_401(context, publisher):
    response = client.post(
        _url(context.connection),
        json=_ttn_payload(),
        headers=_auth("linx_ingest_wrong"),
    )

    assert response.status_code == 401
    assert publisher.events == []


def test_jwt_not_accepted(context, publisher, auth_headers):
    response = client.post(
        _url(context.connection),
        json=_ttn_payload(),
        headers=auth_headers,
    )

    assert response.status_code == 401
    assert publisher.events == []


def test_service_token_not_accepted(context, publisher):
    response = client.post(
        _url(context.connection),
        json=_ttn_payload(),
        headers={"X-Service-Token": "x" * 32},
    )

    assert response.status_code == 401
    assert publisher.events == []


def test_missing_connection_404(context, publisher):
    response = client.post(
        f"/api/v1/ingest/v1/ttn/{uuid.uuid4()}",
        json=_ttn_payload(),
        headers=_auth(context.token),
    )

    assert response.status_code == 404
    assert publisher.events == []


def test_provider_mismatch_404(context, publisher):
    response = client.post(
        _url(context.connection, provider_type="chirpstack"),
        json=_ttn_payload(),
        headers=_auth(context.token),
    )

    assert response.status_code == 404
    assert publisher.events == []


def test_cross_app_rejected(context, publisher):
    other_tenant = Tenant(id=uuid.uuid4(), name="Outro")
    other_app = Application(
        id=uuid.uuid4(), tenant_id=other_tenant.id, name="Outra"
    )
    context.db.add_all([other_tenant, other_app])
    context.db.commit()
    context.db.add(
        Device(
            dev_eui=DEV_EUI,
            app_id=other_app.id,
            device_profile_id=uuid.uuid4(),
            join_eui="0011223344556677",
            app_key=b"encrypted",
        )
    )
    context.db.commit()

    response = client.post(
        _url(context.connection),
        json=_ttn_payload(),
        headers=_auth(context.token),
    )

    assert response.status_code == 404
    assert publisher.events == []

    # app_id de outra aplicação no payload também é rejeitado.
    response = client.post(
        _url(context.connection),
        json=_ttn_payload(dev_eui="1111111111111111", app_id=other_app.id),
        headers=_auth(context.token),
    )
    assert response.status_code == 404
    assert publisher.events == []


def test_unknown_device_is_rejected(context, publisher):
    response = client.post(
        _url(context.connection),
        json=_ttn_payload(),
        headers=_auth(context.token),
    )

    assert response.status_code == 404
    assert publisher.events == []


def test_device_from_another_connection_is_rejected(context, publisher):
    other_token = generate_ingest_token()
    other_connection = NetworkConnection(
        id=uuid.uuid4(),
        tenant_id=context.tenant.id,
        app_id=context.application.id,
        name="TTN secundária",
        provider_type="ttn",
        config_encrypted=None,
        ingest_token_hash=hash_ingest_token(
            other_token, settings.linx_key_pepper
        ),
        is_default=False,
        status="active",
    )
    context.db.add(other_connection)
    context.db.commit()
    context.db.add(_linked_device(context, other_connection))
    context.db.commit()

    response = client.post(
        _url(context.connection),
        json=_ttn_payload(),
        headers=_auth(context.token),
    )

    assert response.status_code == 404
    assert publisher.events == []


def test_same_dev_eui_in_two_tenants_ingested_by_own_connection(
    context, publisher
):
    context.db.add(_linked_device(context, context.connection))
    other_tenant = Tenant(id=uuid.uuid4(), name="Outro")
    other_app = Application(
        id=uuid.uuid4(), tenant_id=other_tenant.id, name="Outra"
    )
    other_token = generate_ingest_token()
    other_connection = NetworkConnection(
        id=uuid.uuid4(),
        tenant_id=other_tenant.id,
        app_id=other_app.id,
        name="TTN Outro",
        provider_type="ttn",
        config_encrypted=None,
        ingest_token_hash=hash_ingest_token(
            other_token, settings.linx_key_pepper
        ),
        is_default=True,
        status="active",
    )
    context.db.add_all([other_tenant, other_app])
    context.db.commit()
    context.db.add(other_connection)
    context.db.commit()
    context.db.add(
        Device(
            dev_eui=DEV_EUI,
            app_id=other_app.id,
            device_profile_id=uuid.uuid4(),
            join_eui="0011223344556677",
            app_key=b"encrypted",
            network_connection_id=other_connection.id,
        )
    )
    context.db.commit()

    first = client.post(
        _url(context.connection),
        json=_ttn_payload(),
        headers=_auth(context.token),
    )
    second = client.post(
        _url(other_connection),
        json=_ttn_payload(),
        headers=_auth(other_token),
    )

    assert first.status_code == 202, first.text
    assert second.status_code == 202, second.text
    assert len(publisher.events) == 2
    assert {event.network_connection_id for event in publisher.events} == {
        context.connection.id,
        other_connection.id,
    }


def test_connection_with_mismatched_app_tenant_is_rejected(context, publisher):
    other_tenant = Tenant(id=uuid.uuid4(), name="Outro")
    context.db.add(other_tenant)
    context.db.commit()
    context.application.tenant_id = other_tenant.id
    context.db.add(_linked_device(context, context.connection))
    context.db.commit()

    response = client.post(
        _url(context.connection),
        json=_ttn_payload(),
        headers=_auth(context.token),
    )

    assert response.status_code == 404
    assert response.json() == {"detail": "Connection not found!"}
    assert publisher.events == []


def test_malformed_nested_payload_returns_422(context, publisher):
    context.db.add(_linked_device(context, context.connection))
    context.db.commit()

    response = client.post(
        _url(context.connection),
        json={
            "end_device_ids": {"dev_eui": DEV_EUI},
            "uplink_message": ["not", "an", "object"],
        },
        headers=_auth(context.token),
    )

    assert response.status_code == 422
    assert publisher.events == []


def test_invalid_payload_not_published(context, publisher):
    response = client.post(
        _url(context.connection),
        json={"uplink_message": {}},
        headers=_auth(context.token),
    )

    assert response.status_code == 422
    assert publisher.events == []


def test_unknown_provider_normalizer_rejected():
    with pytest.raises(NormalizationError, match="unsupported"):
        normalize("bogus", {}, uuid.uuid4(), uuid.uuid4())
