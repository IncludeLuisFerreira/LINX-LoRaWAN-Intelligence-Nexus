from fastapi.testclient import TestClient

from controle_api.main import app


def test_health_checks_database(db_session):
    with TestClient(app) as client:
        response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "db": True}
