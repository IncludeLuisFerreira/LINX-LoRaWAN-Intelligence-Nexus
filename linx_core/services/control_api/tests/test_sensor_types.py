"""Testes do catálogo de templates de sensor_type (#409)."""

from control_api.sensor_types import (
    SENSOR_TYPE_TEMPLATES,
    resolve_sensor_type,
    sensor_type_catalog,
)


def test_catalog_has_expected_types():
    assert set(SENSOR_TYPE_TEMPLATES) == {
        "temperature",
        "humidity",
        "weather",
        "generic",
    }
    temp = SENSOR_TYPE_TEMPLATES["temperature"]
    assert temp.label == "Temperatura"
    assert [f.field_name for f in temp.fields] == ["temperature", "battery"]
    gauge = temp.fields[0]
    assert gauge.chart_type == "gauge"
    assert gauge.unit == "°C"
    assert gauge.min == -20.0
    assert gauge.max == 60.0


def test_generic_has_no_fields():
    assert SENSOR_TYPE_TEMPLATES["generic"].label == "Genérico"
    assert SENSOR_TYPE_TEMPLATES["generic"].fields == []


def test_resolve_unknown_returns_none():
    assert resolve_sensor_type("nope") is None
    assert resolve_sensor_type("temperature").label == "Temperatura"


def test_sensor_type_catalog_returns_dicts():
    catalog = sensor_type_catalog()
    ids = {item["id"] for item in catalog}
    assert ids == {"temperature", "humidity", "weather", "generic"}

    temp = next(item for item in catalog if item["id"] == "temperature")
    assert temp["label"] == "Temperatura"
    assert temp["fields"][0]["field_name"] == "temperature"
    assert temp["fields"][0]["min"] == -20.0
