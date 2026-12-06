from fastapi.testclient import TestClient

from control_api.main import app


def test_openapi_lists_control_plane_routes(db_session):
    with TestClient(app) as client:
        response = client.get("/openapi.json")
    assert response.status_code == 200
    paths = response.json()["paths"]
    assert "/api/v1/rules" in paths
    assert "/api/v1/device-profile/" in paths
