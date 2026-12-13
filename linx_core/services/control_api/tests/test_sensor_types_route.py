"""Testes da rota GET /api/v1/sensor-types (#409)."""

from fastapi.testclient import TestClient

from control_api.main import app

client = TestClient(app)


def test_list_sensor_types(auth_headers):
    response = client.get("/api/v1/sensor-types", headers=auth_headers)

    assert response.status_code == 200, response.text
    items = response.json()
    assert {item["id"] for item in items} == {
        "temperature",
        "humidity",
        "weather",
        "generic",
    }
    temp = next(item for item in items if item["id"] == "temperature")
    assert temp["label"] == "Temperatura"
    assert temp["fields"][0]["field_name"] == "temperature"


def test_list_sensor_types_requires_auth():
    assert client.get("/api/v1/sensor-types").status_code == 401
