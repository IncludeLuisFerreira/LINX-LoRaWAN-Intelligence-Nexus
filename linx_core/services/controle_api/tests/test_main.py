from fastapi.testclient import TestClient

from controle_api.main import app


def test_openapi_lists_rules_route(db_session):
    with TestClient(app) as client:
        response = client.get("/openapi.json")
    assert response.status_code == 200
    assert "/api/v1/rules" in response.json()["paths"]
