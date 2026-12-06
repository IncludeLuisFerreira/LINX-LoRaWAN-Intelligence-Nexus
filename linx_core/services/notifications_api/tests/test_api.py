import logging
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from notifications_api.config import settings
from notifications_api.dispatch import ChannelResult, DispatchResult
from notifications_api.main import app, create_app

TOKEN = "t" * 32


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(settings, "notifications_service_token", TOKEN)
    monkeypatch.setattr(
        settings, "notification_default_channels", ["telegram"]
    )
    monkeypatch.setattr(settings, "telegram_default_chat_id", "42")
    return TestClient(app)


def _headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKEN}"}


def test_health(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_create_app_silences_http_client_loggers():
    logging.getLogger("httpx2").setLevel(logging.NOTSET)
    logging.getLogger("httpcore2").setLevel(logging.NOTSET)

    create_app()

    assert logging.getLogger("httpx2").level == logging.WARNING
    assert logging.getLogger("httpcore2").level == logging.WARNING


def test_requires_bearer_token(client):
    response = client.post("/api/v1/notifications/application", json={})
    assert response.status_code == 401


def test_rejects_invalid_action_type(client, monkeypatch):
    monkeypatch.setattr(
        "notifications_api.main.notify_application",
        lambda *args, **kwargs: None,
    )
    response = client.post(
        "/api/v1/notifications/application",
        headers=_headers(),
        json={
            "application_id": str(uuid4()),
            "action_type": "downlink",
            "message": "x",
        },
    )
    assert response.status_code == 422


def test_returns_per_channel_results(client, monkeypatch):
    result = DispatchResult(
        application_id="app-1",
        delivered=True,
        results=[ChannelResult("telegram", True)],
    )
    monkeypatch.setattr(
        "notifications_api.main.notify_application",
        lambda *args, **kwargs: result,
    )
    response = client.post(
        "/api/v1/notifications/application",
        headers=_headers(),
        json={
            "application_id": str(uuid4()),
            "action_type": "telegram",
            "message": "x",
        },
    )
    assert response.status_code == 200
    assert response.json()["delivered"] is True


def test_returns_partial_failure(client, monkeypatch):
    result = DispatchResult(
        application_id="app-1",
        delivered=True,
        results=[
            ChannelResult("telegram", True),
            ChannelResult("email", False, "smtp down"),
        ],
    )
    monkeypatch.setattr(
        "notifications_api.main.notify_application",
        lambda *args, **kwargs: result,
    )
    response = client.post(
        "/api/v1/notifications/application",
        headers=_headers(),
        json={"application_id": str(uuid4()), "message": "x"},
    )
    assert response.status_code == 200
    assert response.json()["results"][1]["ok"] is False
