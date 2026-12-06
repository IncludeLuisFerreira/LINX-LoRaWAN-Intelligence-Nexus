import httpx2
import pytest

from control_api.config import ControleSettings
from control_api.notifications_client import (
    NotificationsClient,
    ensure_notifications_configured,
)

TOKEN = "t" * 32


def _client(handler):
    return NotificationsClient(
        "http://notifications:8000",
        TOKEN,
        timeout=10.0,
        client=httpx2.Client(transport=httpx2.MockTransport(handler)),
    )


def test_posts_action_type_and_bearer_token():
    captured = {}

    def handler(request):
        captured["url"] = str(request.url)
        captured["auth"] = request.headers["authorization"]
        captured["body"] = request.read().decode()
        return httpx2.Response(200, json={"delivered": True, "results": []})

    assert (
        _client(handler).notify_application(
            application_id="app-1",
            action_type="telegram",
            message="alerta",
            alert_id="alert-1",
        )
        is True
    )
    assert captured["url"] == (
        "http://notifications:8000/api/v1/notifications/application"
    )
    assert captured["auth"] == f"Bearer {TOKEN}"
    assert '"action_type":"telegram"' in captured["body"].replace(" ", "")
    assert '"alert_id":"alert-1"' in captured["body"].replace(" ", "")


def test_returns_false_when_not_delivered():
    def handler(request):
        return httpx2.Response(200, json={"delivered": False, "results": []})

    client = _client(handler)
    assert (
        client.notify_application(
            application_id="app-1", action_type="email", message="x"
        )
        is False
    )


def test_returns_false_on_http_error():
    client = _client(lambda request: httpx2.Response(503, text="down"))
    assert (
        client.notify_application(
            application_id="app-1", action_type="email", message="x"
        )
        is False
    )


def test_returns_false_on_transport_error():
    def handler(request):
        raise httpx2.ConnectError("offline")

    client = _client(handler)
    assert (
        client.notify_application(
            application_id="app-1", action_type="email", message="x"
        )
        is False
    )


def test_requires_token_when_url_configured(jwt_public_key):
    settings = ControleSettings(
        _env_file=None,
        database_url="postgresql+psycopg://u:p@db/db",
        jwt_public_key=jwt_public_key,
        notifications_api_url="http://notifications:8000",
        notifications_service_token="",
    )
    with pytest.raises(RuntimeError, match="NOTIFICATIONS_SERVICE_TOKEN"):
        ensure_notifications_configured(settings)


def test_empty_url_disables_notifications(jwt_public_key):
    settings = ControleSettings(
        _env_file=None,
        database_url="postgresql+psycopg://u:p@db/db",
        jwt_public_key=jwt_public_key,
        notifications_api_url="",
        notifications_service_token="",
    )
    ensure_notifications_configured(settings)


def test_client_does_not_log_token(caplog):
    def handler(request):
        raise httpx2.ConnectError("offline")

    client = _client(handler)
    with caplog.at_level("WARNING"):
        client.notify_application(
            application_id="app-1", action_type="telegram", message="x"
        )
    assert TOKEN not in caplog.text
