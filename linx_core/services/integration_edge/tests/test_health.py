from fastapi.testclient import TestClient

import integration_edge.main as main_module
from integration_edge.main import app


def test_health_ok():
    with TestClient(app) as client:
        response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_ready_checks_redis(monkeypatch):
    def _down() -> bool:
        return False

    monkeypatch.setattr(main_module, "redis_ready", _down)
    with TestClient(app) as client:
        response = client.get("/ready")
    assert response.status_code == 503
    assert response.json() == {"status": "unavailable", "redis": False}


def test_ready_ok_when_redis_available(monkeypatch):
    monkeypatch.setattr(main_module, "redis_ready", lambda: True)
    with TestClient(app) as client:
        response = client.get("/ready")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "redis": True}
