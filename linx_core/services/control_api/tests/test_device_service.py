"""Testes do DeviceService (#375/#376)."""

import uuid
from pathlib import Path

import pytest
from chirpstack_api import api
from fastapi import HTTPException
from linx_shared.core.exceptions import ExternalServiceError
from linx_shared.models.application import Application
from linx_shared.models.device import Device
from linx_shared.models.network_connection import NetworkConnection
from linx_shared.models.tenant import Tenant
from linx_shared.schemas.device import DeviceCreate

from control_api.providers.base import ProviderPermanentError
from control_api.services import device_service as device_service_module
from control_api.services.device_service import DeviceService
from tests.fakes import FakeChirpStackClient

PROFILE_ID = "11111111-1111-4111-8111-111111111111"
DEV_EUI = "1122334455667788"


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
    return fake


def _payload(app_id, dev_eui: str = DEV_EUI) -> DeviceCreate:
    return DeviceCreate(
        dev_eui=dev_eui,
        app_id=app_id,
        join_eui="0011223344556677",
        app_key="00112233445566778899aabbccddeeff",
        device_profile_id=uuid.UUID(PROFILE_ID),
        nickname="Sensor 1",
    )


def test_provision_calls_chirpstack_and_persists(
    db_session, application, chirpstack
):
    service = DeviceService()

    device = service.provision(
        db_session, chirpstack, _payload(application.id)
    )

    assert device.id is not None
    assert device.app_id == application.id
    assert device.dev_eui == DEV_EUI
    assert len(chirpstack.created) == 1
    assert chirpstack.created[0].application_id == str(application.id)
    assert chirpstack.created_keys == [
        (DEV_EUI, "00112233445566778899aabbccddeeff")
    ]
    assert db_session.get(Device, device.id) is not None


def test_provision_duplicate_409(db_session, application, chirpstack):
    service = DeviceService()
    service.provision(db_session, chirpstack, _payload(application.id))

    with pytest.raises(HTTPException) as exc:
        service.provision(db_session, chirpstack, _payload(application.id))

    assert exc.value.status_code == 409
    assert exc.value.detail == "Device already exists!"
    assert len(chirpstack.created) == 1


def test_provision_chirpstack_failure_rolls_back(
    db_session, application, chirpstack
):
    chirpstack.create_error = ExternalServiceError(
        "chirpstack", "create_device", "boom"
    )
    service = DeviceService()

    with pytest.raises(HTTPException) as exc:
        service.provision(db_session, chirpstack, _payload(application.id))

    assert exc.value.status_code == 502
    assert chirpstack.deleted == []
    assert (
        db_session.query(Device)
        .filter(Device.app_id == application.id)
        .count()
        == 0
    )


def test_remove_deletes_chirpstack_then_db(
    db_session, application, chirpstack
):
    service = DeviceService()
    service.provision(db_session, chirpstack, _payload(application.id))

    service.remove_by_dev_eui(
        db_session, chirpstack, application.id, DEV_EUI.upper()
    )

    assert chirpstack.deleted == [DEV_EUI]
    assert (
        db_session.query(Device)
        .filter(Device.app_id == application.id)
        .count()
        == 0
    )


class RecordingAdapter:
    def __init__(self) -> None:
        self.connection = None
        self.provisioned: list[tuple] = []
        self.deprovisioned: list[str] = []

    def provision_device(self, device, app_key, connection):
        self.connection = connection
        self.provisioned.append((device, app_key))

    def deprovision_device(self, dev_eui, connection):
        self.deprovisioned.append(dev_eui)


def test_provision_routes_through_default_adapter(
    db_session, application, monkeypatch
):
    connection = NetworkConnection(
        id=uuid.uuid4(),
        tenant_id=application.tenant_id,
        app_id=application.id,
        name="TTN",
        provider_type="ttn",
        config_encrypted=None,
        ingest_token_hash=uuid.uuid4().bytes * 2,
        is_default=True,
    )
    db_session.add(connection)
    db_session.commit()

    adapter = RecordingAdapter()

    def factory(connection, **_kwargs):
        adapter.connection = connection
        return adapter

    monkeypatch.setattr(device_service_module, "get_adapter", factory)

    device = DeviceService().provision(
        db_session, None, _payload(application.id)
    )

    assert adapter.connection.provider_type == "ttn"
    assert len(adapter.provisioned) == 1
    assert device.network_connection_id == connection.id
    assert device.external_provider_device_id == DEV_EUI


def test_remove_routes_through_device_connection(
    db_session, application, monkeypatch
):
    connection = NetworkConnection(
        id=uuid.uuid4(),
        tenant_id=application.tenant_id,
        app_id=application.id,
        name="TTN",
        provider_type="ttn",
        config_encrypted=None,
        ingest_token_hash=uuid.uuid4().bytes * 2,
        is_default=True,
    )
    db_session.add(connection)
    db_session.commit()

    adapter = RecordingAdapter()

    def factory(connection, **_kwargs):
        adapter.connection = connection
        return adapter

    monkeypatch.setattr(device_service_module, "get_adapter", factory)
    device = DeviceService().provision(
        db_session, None, _payload(application.id)
    )

    DeviceService().remove_by_dev_eui(
        db_session, None, application.id, DEV_EUI
    )

    assert device.id is not None
    assert adapter.deprovisioned == [DEV_EUI]


def test_services_do_not_import_chirpstack_api():
    for module in (
        device_service_module,
        __import__(
            "control_api.services.downlink_service",
            fromlist=["downlink_service"],
        ),
    ):
        source = Path(module.__file__).read_text(encoding="utf-8")
        assert "chirpstack_api" not in source
        assert "from control_api.chirpstack" not in source


def test_list_filters_by_app(db_session, application):
    other = Application(
        id=uuid.uuid4(), tenant_id=application.tenant_id, name="Outra"
    )
    db_session.add(other)
    db_session.add_all(
        [
            Device(
                dev_eui=DEV_EUI,
                app_id=application.id,
                device_profile_id=uuid.UUID(PROFILE_ID),
                join_eui="0011223344556677",
                app_key=b"encrypted",
            ),
            Device(
                dev_eui="2233445566778899",
                app_id=other.id,
                device_profile_id=uuid.UUID(PROFILE_ID),
                join_eui="0011223344556677",
                app_key=b"encrypted",
            ),
        ]
    )
    db_session.commit()

    devices = DeviceService().list_for_app(
        db_session, application.id, skip=0, limit=100
    )

    assert [device.dev_eui for device in devices] == [DEV_EUI]


def test_provision_provider_permanent_error_returns_502(
    db_session, application, monkeypatch
):
    class FailingAdapter:
        def provision_device(self, *args, **kwargs):
            raise ProviderPermanentError("status 401")

    monkeypatch.setattr(
        device_service_module,
        "get_adapter",
        lambda *args, **kwargs: FailingAdapter(),
    )

    with pytest.raises(HTTPException) as exc:
        DeviceService().provision(db_session, None, _payload(application.id))

    assert exc.value.status_code == 502
    assert "status 401" in exc.value.detail
