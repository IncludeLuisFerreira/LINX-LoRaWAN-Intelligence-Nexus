import json
from pathlib import Path

from fastapi.testclient import TestClient

from identity_api.main import app

client = TestClient(app)

STUB_PATH = Path(__file__).resolve().parents[4] / "docs" / "openapi-stub.json"


def _openapi() -> dict:
    response = client.get("/openapi.json")
    assert response.status_code == 200
    return response.json()


def test_openapi_does_not_expose_migrated_tenant_routes():
    paths = _openapi()["paths"]

    assert "/api/v1/tenant" not in paths
    assert "/api/v1/tenant/" not in paths
    assert "/api/v1/tenant/{tenant_id}" not in paths
    assert "/api/v1/tenant/{tenant_id}/members" not in paths
    assert "/api/v1/tenant/{tenant_id}/members/{user_id}" not in paths


def test_openapi_does_not_expose_migrated_application_routes():
    paths = _openapi()["paths"]

    assert "/api/v1/tenant/{tenant_id}/applications" not in paths
    assert (
        "/api/v1/tenant/{tenant_id}/applications/{application_id}" not in paths
    )


def test_openapi_does_not_expose_migrated_job_status_route():
    paths = _openapi()["paths"]

    assert "/api/v1/tenant/{tenant_id}/jobs/{job_id}" not in paths


def test_openapi_does_not_expose_migrated_device_routes():
    paths = _openapi()["paths"]

    assert "/api/v1/devices" not in paths
    assert "/api/v1/devices/{device_id}" not in paths


def test_openapi_exposes_auth_routes():
    paths = _openapi()["paths"]
    login = paths["/api/v1/auth/login"]["post"]
    token = paths["/api/v1/auth/token"]["post"]

    assert "application/json" in login["requestBody"]["content"]
    assert (
        "application/x-www-form-urlencoded" in token["requestBody"]["content"]
    )
    for operation in (login, token):
        assert "X-Service-Token" not in {
            parameter["name"] for parameter in operation.get("parameters", [])
        }


def test_openapi_exposes_refresh_route():
    paths = _openapi()["paths"]
    refresh = paths["/api/v1/auth/refresh"]["post"]

    parameters = {
        parameter["name"]: parameter
        for parameter in refresh.get("parameters", [])
    }
    assert parameters["refresh_token"]["in"] == "cookie"
    assert "X-Service-Token" not in parameters
    assert "401" in refresh["responses"]
    assert refresh["responses"]["200"]["content"]["application/json"]


def test_openapi_does_not_expose_migrated_device_profile_route():
    paths = _openapi()["paths"]

    assert "/api/v1/device-profile/" not in paths


def test_openapi_exposes_logout_csrf_header():
    logout = _openapi()["paths"]["/api/v1/auth/logout"]["post"]

    parameters = {
        parameter["name"]: parameter
        for parameter in logout.get("parameters", [])
    }
    assert parameters["X-Requested-With"]["required"] is True
    assert "403" in logout["responses"]
    assert logout["responses"]["204"]


def test_openapi_stub_file_matches_live_spec():
    stub = json.loads(STUB_PATH.read_text())

    assert stub == app.openapi()


def test_openapi_exposes_invite_endpoint():
    paths = _openapi()["paths"]

    post = paths["/api/v1/tenant/{tenant_id}/invite"]["post"]
    assert post["responses"]["201"]
    schema = _openapi()["components"]["schemas"]["InviteResponse"]
    assert "invite_token" in schema["properties"]
