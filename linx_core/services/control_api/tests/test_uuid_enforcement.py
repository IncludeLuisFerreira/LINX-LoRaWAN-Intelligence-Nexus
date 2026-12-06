from uuid import UUID, uuid1, uuid4, uuid5

import pytest
from fastapi.testclient import TestClient

from control_api.main import app

SERVICE_TOKEN = "test-service-token-0123456789abcdef"
client = TestClient(app, headers={"X-Service-Token": SERVICE_TOKEN})

_NAMESPACE = UUID("00000000-0000-0000-0000-000000000000")
NON_V4 = [
    uuid1(),
    uuid5(_NAMESPACE, "abc"),
]


@pytest.mark.parametrize("value", NON_V4)
def test_devices_query_param_rejects_non_v4_app_id(value: UUID) -> None:
    response = client.get("/api/v1/devices", params={"app_id": str(value)})

    assert response.status_code == 422
    assert "version 4" in response.text.lower()


def test_create_device_body_rejects_non_v4_device_profile() -> None:
    payload = {
        "dev_eui": "1122334455667788",
        "app_id": str(uuid4()),
        "join_eui": "0011223344556677",
        "app_key": "00112233445566778899aabbccddeeff",
        "device_profile_id": str(uuid5(_NAMESPACE, "perfil")),
    }

    response = client.post("/api/v1/devices", json=payload)

    assert response.status_code == 422
    assert "version 4" in response.text.lower()


@pytest.mark.parametrize("value", NON_V4)
def test_applications_path_rejects_non_v4_tenant(value: UUID) -> None:
    response = client.get(f"/api/v1/tenant/{value}/applications")

    assert response.status_code == 422
    assert "version 4" in response.text.lower()


@pytest.mark.parametrize("value", NON_V4)
def test_tenant_path_rejects_non_v4_tenant(value: UUID) -> None:
    response = client.get(f"/api/v1/tenant/{value}")

    assert response.status_code == 422
    assert "version 4" in response.text.lower()


@pytest.mark.parametrize("value", ["not-a-uuid", "3f3b3", "12345"])
def test_tenant_path_rejects_invalid_uuid(value: str) -> None:
    response = client.get(f"/api/v1/tenant/{value}")

    assert response.status_code == 422
    assert "uuid" in response.text.lower()


def test_valid_v4_tenant_id_reaches_handler(db_session) -> None:
    response = client.get(f"/api/v1/tenant/{uuid4()}")

    assert response.status_code == 404
    assert response.json() == {"detail": "Tenant not found!"}
