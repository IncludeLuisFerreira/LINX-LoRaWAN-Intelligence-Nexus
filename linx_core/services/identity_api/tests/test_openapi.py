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


def test_openapi_exposes_tenant_crud():
    paths = _openapi()["paths"]

    assert "get" in paths["/api/v1/tenant"]
    assert "post" in paths["/api/v1/tenant/"]
    assert {"get", "patch", "delete"} <= set(
        paths["/api/v1/tenant/{tenant_id}"]
    )


def test_openapi_exposes_applications_crud():
    paths = _openapi()["paths"]

    assert {"get", "post"} <= set(
        paths["/api/v1/tenant/{tenant_id}/applications"]
    )
    assert {"get", "patch", "delete"} <= set(
        paths["/api/v1/tenant/{tenant_id}/applications/{application_id}"]
    )
    provision = paths[
        "/api/v1/tenant/{tenant_id}/applications/{application_id}" "/provision"
    ]
    assert "post" in provision
    assert "404" in provision["post"]["responses"]


def test_openapi_exposes_job_status_endpoint():
    paths = _openapi()["paths"]
    status = paths["/api/v1/tenant/{tenant_id}/jobs/{job_id}"]["get"]
    assert "404" in status["responses"]


def test_openapi_schemas_have_id_uuid_and_name():
    schemas = _openapi()["components"]["schemas"]

    for schema_name in ("TenantResponse", "ApplicationResponse"):
        properties = schemas[schema_name]["properties"]
        assert properties["id"]["type"] == "string"
        assert properties["id"]["format"] == "uuid"
        assert "name" in properties


def test_openapi_exposes_device_nickname_and_patch():
    spec = _openapi()
    paths = spec["paths"]

    assert {"get", "post"} <= set(paths["/api/v1/devices"])
    assert "patch" in paths["/api/v1/devices/{device_id}"]

    schemas = spec["components"]["schemas"]
    assert "nickname" in schemas["DeviceCreate"]["properties"]
    assert "nickname" in schemas["DeviceResponse"]["properties"]
    assert set(schemas["DeviceUpdate"]["properties"]) == {"nickname"}


def test_openapi_list_endpoints_expose_pagination():
    paths = _openapi()["paths"]

    for path in (
        "/api/v1/devices",
        "/api/v1/tenant/{tenant_id}/applications",
    ):
        parameters = {
            parameter["name"]
            for parameter in paths[path]["get"].get("parameters", [])
        }
        assert {"skip", "limit"} <= parameters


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


def test_openapi_stub_file_matches_live_spec():
    stub = json.loads(STUB_PATH.read_text())

    assert stub == app.openapi()


def test_openapi_exposes_invite_endpoint():
    paths = _openapi()["paths"]

    post = paths["/api/v1/tenant/{tenant_id}/invite"]["post"]
    assert post["responses"]["201"]
    schema = _openapi()["components"]["schemas"]["InviteResponse"]
    assert "invite_token" in schema["properties"]
