"""Testes do provisionamento que materializa telemetry_field (#409).

Testa ``DeviceService.provision`` diretamente (padrão de
``test_device_service.py``), não via rota: a rota ``/internal/v1/...`` faz
provisionamento inline e não passa por ``DeviceService``.
"""

import uuid

import pytest
from chirpstack_api import api
from fastapi import HTTPException
from linx_shared.models.application import Application
from linx_shared.models.device import Device
from linx_shared.models.tenant import Tenant
from linx_shared.schemas.device import DeviceCreate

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


def _payload(app_id, sensor_type=None) -> DeviceCreate:
    return DeviceCreate(
        dev_eui=DEV_EUI,
        app_id=app_id,
        join_eui="0011223344556677",
        app_key="00112233445566778899aabbccddeeff",
        device_profile_id=uuid.UUID(PROFILE_ID),
        sensor_type=sensor_type,
    )


def test_provision_expands_sensor_type(db_session, application, chirpstack):
    device = DeviceService().provision(
        db_session, chirpstack, _payload(application.id, "temperature")
    )

    assert device.sensor_type == "temperature"
    assert [f.field_name for f in device.telemetry_fields] == [
        "temperature",
        "battery",
    ]
    assert device.telemetry_fields[0].chart_type == "gauge"
    assert device.telemetry_fields[0].unit == "°C"


def test_provision_unknown_sensor_type_400(
    db_session, application, chirpstack
):
    with pytest.raises(HTTPException) as exc:
        DeviceService().provision(
            db_session, chirpstack, _payload(application.id, "nope")
        )

    assert exc.value.status_code == 400
    assert exc.value.detail == "Unknown sensor_type"
    # Falha antes do ChirpStack: nenhum device provisionado, nada persistido.
    assert chirpstack.created == []
    assert (
        db_session.query(Device)
        .filter(Device.app_id == application.id)
        .count()
        == 0
    )


def test_provision_null_sensor_type_no_fields(
    db_session, application, chirpstack
):
    device = DeviceService().provision(
        db_session, chirpstack, _payload(application.id)
    )

    assert device.sensor_type is None
    assert device.telemetry_fields == []


def test_list_returns_telemetry_fields(db_session, application, chirpstack):
    DeviceService().provision(
        db_session, chirpstack, _payload(application.id, "humidity")
    )

    devices = DeviceService().list_for_app(
        db_session, application.id, skip=0, limit=100
    )

    assert len(devices) == 1
    assert [f.field_name for f in devices[0].telemetry_fields] == [
        "humidity",
        "battery",
    ]
