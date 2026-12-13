"""Testes do model TelemetryField e da coluna Device.sensor_type (#409)."""

from uuid import uuid4

import pytest
from sqlalchemy.exc import IntegrityError

from linx_shared.models.application import Application
from linx_shared.models.device import Device
from linx_shared.models.telemetry_field import TelemetryField
from linx_shared.models.tenant import Tenant


def _make_device(db_session, dev_eui: str = "aabbccddeeff0011") -> Device:
    tenant = Tenant(id=uuid4(), name="ACME")
    application = Application(id=uuid4(), tenant_id=tenant.id, name="Fábrica")
    db_session.add_all([tenant, application])
    db_session.flush()

    device = Device(
        dev_eui=dev_eui,
        app_id=application.id,
        join_eui="0011223344556677",
        app_key=b"encrypted-app-key",
        device_profile_id=uuid4(),
    )
    db_session.add(device)
    db_session.flush()
    return device


def test_telemetry_field_defaults(db_session):
    device = _make_device(db_session)

    field = TelemetryField(device_id=device.id, field_name="temperature")
    db_session.add(field)
    db_session.commit()
    db_session.refresh(field)

    assert field.id is not None
    assert field.chart_type == "line"
    assert field.aggregation == "none"
    assert field.min_value is None
    assert field.max_value is None
    assert field.sort_order == 0


def test_telemetry_field_unique_per_device(db_session):
    device = _make_device(db_session)

    db_session.add(
        TelemetryField(device_id=device.id, field_name="temperature")
    )
    db_session.add(
        TelemetryField(device_id=device.id, field_name="temperature")
    )
    with pytest.raises(IntegrityError):
        db_session.flush()


def test_device_sensor_type_defaults_null(db_session):
    device = _make_device(db_session)

    assert device.sensor_type is None
    assert device.telemetry_fields == []


def test_device_telemetry_fields_relationship(db_session):
    device = _make_device(db_session)

    device.telemetry_fields = [
        TelemetryField(
            field_name="temperature",
            label="Temperatura",
            unit="°C",
            chart_type="gauge",
            aggregation="none",
            min_value=-20.0,
            max_value=60.0,
            sort_order=0,
        ),
        TelemetryField(
            field_name="battery",
            label="Bateria",
            unit="%",
            chart_type="number",
            sort_order=1,
        ),
    ]
    db_session.commit()
    db_session.refresh(device)

    assert [f.field_name for f in device.telemetry_fields] == [
        "temperature",
        "battery",
    ]
