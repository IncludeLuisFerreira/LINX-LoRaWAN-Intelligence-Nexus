"""Testes dos schemas de device com sensor_type e telemetry_fields (#409)."""

from linx_shared.models.telemetry_field import TelemetryField
from linx_shared.schemas.device import (
    DeviceCreate,
    DeviceResponse,
    TelemetryFieldResponse,
)

_APP_ID = "00000000-0000-4000-8000-000000000000"
_PROFILE_ID = "11111111-1111-4111-8111-111111111111"


def _base() -> dict:
    return {
        "dev_eui": "aabbccddeeff0011",
        "app_id": _APP_ID,
        "join_eui": "0011223344556677",
        "app_key": "00112233445566778899aabbccddeeff",
        "device_profile_id": _PROFILE_ID,
    }


def test_device_create_accepts_sensor_type():
    assert (
        DeviceCreate(**{**_base(), "sensor_type": "temperature"}).sensor_type
        == "temperature"
    )  # noqa: E501
    assert DeviceCreate(**_base()).sensor_type is None


def test_telemetry_field_response_from_attributes():
    field = TelemetryField(
        field_name="temperature",
        label="Temperatura",
        unit="°C",
        chart_type="gauge",
        aggregation="none",
        min_value=-20.0,
        max_value=60.0,
        sort_order=0,
    )
    out = TelemetryFieldResponse.model_validate(field)
    assert out.field_name == "temperature"
    assert out.label == "Temperatura"
    assert out.unit == "°C"
    assert out.chart_type == "gauge"
    assert out.aggregation == "none"
    assert out.min_value == -20.0
    assert out.max_value == 60.0
    assert out.sort_order == 0


def test_device_response_declares_new_fields():
    fields = DeviceResponse.model_fields
    assert "sensor_type" in fields
    assert "telemetry_fields" in fields
