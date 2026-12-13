"""Testes do ChirpStackAdapter sem regressão de contrato (#376)."""

import uuid

import pytest
from chirpstack_api import api
from linx_shared.core.exceptions import ExternalServiceError
from linx_shared.models.network_connection import NetworkConnection
from linx_shared.schemas.device import DeviceCreate

from control_api.providers.base import (
    DeviceProfileNotFound,
    ProviderValidationError,
)
from control_api.providers.chirpstack_adapter import ChirpStackAdapter
from tests.fakes import FakeChirpStackClient

PROFILE_ID = "11111111-1111-4111-8111-111111111111"
DEV_EUI = "1122334455667788"
APP_KEY = "00112233445566778899aabbccddeeff"


def _connection() -> NetworkConnection:
    return NetworkConnection(
        id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        app_id=uuid.uuid4(),
        name="ChirpStack",
        provider_type="chirpstack",
        config_encrypted=None,
        ingest_token_hash=b"x" * 32,
        is_default=True,
        status="active",
    )


def _device(app_id=None) -> DeviceCreate:
    return DeviceCreate(
        dev_eui=DEV_EUI,
        app_id=app_id or uuid.uuid4(),
        join_eui="0011223344556677",
        app_key=APP_KEY,
        device_profile_id=uuid.UUID(PROFILE_ID),
    )


@pytest.fixture
def client():
    fake = FakeChirpStackClient()
    fake.profiles = [api.DeviceProfileListItem(id=PROFILE_ID, name="perfil")]
    return fake


def test_provision_calls_create_and_keys(client):
    connection = _connection()
    device = _device(connection.app_id)

    ChirpStackAdapter(client).provision_device(device, APP_KEY, connection)

    assert len(client.created) == 1
    assert client.created[0].dev_eui == DEV_EUI
    assert client.created[0].application_id == str(connection.app_id)
    assert client.created_keys == [(DEV_EUI, APP_KEY)]
    assert client.profile_calls == [str(connection.tenant_id)]


def test_provision_unknown_profile_raises(client):
    client.profiles = []

    with pytest.raises(DeviceProfileNotFound):
        ChirpStackAdapter(client).provision_device(
            _device(), APP_KEY, _connection()
        )
    assert client.created == []


def test_provision_profile_lookup_failure_raises_validation(client):
    client.profile_error = ExternalServiceError(
        "chirpstack", "list_device_profiles", "boom"
    )

    with pytest.raises(ProviderValidationError, match="boom"):
        ChirpStackAdapter(client).provision_device(
            _device(), APP_KEY, _connection()
        )


def test_provision_keys_failure_compensates(client):
    client.keys_error = ExternalServiceError(
        "chirpstack", "create_device_keys", "boom"
    )

    with pytest.raises(ExternalServiceError):
        ChirpStackAdapter(client).provision_device(
            _device(), APP_KEY, _connection()
        )
    assert client.deleted == [DEV_EUI]


def test_deprovision_calls_delete(client):
    ChirpStackAdapter(client).deprovision_device(DEV_EUI, _connection())

    assert client.deleted == [DEV_EUI]


def test_send_downlink_calls_enqueue(client):
    ChirpStackAdapter(client).send_downlink(
        DEV_EUI, b"\x01\x02", 10, False, _connection()
    )

    assert client.enqueued == [(DEV_EUI, b"\x01\x02", 10, False)]


def test_validate_connection_lists_profiles(client):
    connection = _connection()

    ChirpStackAdapter(client).validate_connection(connection)

    assert client.profile_calls == [str(connection.tenant_id)]


def test_validate_connection_failure_raises(client):
    client.profile_error = ExternalServiceError(
        "chirpstack", "list_device_profiles", "boom"
    )

    with pytest.raises(ProviderValidationError, match="boom"):
        ChirpStackAdapter(client).validate_connection(_connection())
