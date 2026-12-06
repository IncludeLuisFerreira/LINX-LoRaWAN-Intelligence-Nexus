import logging

import httpx2
import pytest

from notifications_api.config import NotificationSettings
from notifications_api.exceptions import (
    NotificationConfigurationError,
    NotificationDeliveryError,
)
from notifications_api.telegram import send_telegram


def _settings(**overrides):
    base = dict(
        notifications_service_token="t" * 32,
        telegram_bot_token="bot-secret",
        telegram_api_base_url="https://api.telegram.test",
    )
    base.update(overrides)
    return NotificationSettings(_env_file=None, **base)


def test_send_telegram_posts_chat_and_text():
    captured = {}

    def handler(request):
        captured["url"] = str(request.url)
        captured["body"] = request.read().decode()
        return httpx2.Response(200, json={"ok": True})

    client = httpx2.Client(transport=httpx2.MockTransport(handler))
    send_telegram("42", "alerta", settings=_settings(), client=client)

    assert captured["url"] == (
        "https://api.telegram.test/botbot-secret/sendMessage"
    )
    assert '"chat_id":"42"' in captured["body"].replace(" ", "")
    assert '"text":"alerta"' in captured["body"].replace(" ", "")


def test_send_telegram_http_error_is_sanitized():
    def handler(request):
        return httpx2.Response(400, json={"ok": False, "description": "bad"})

    client = httpx2.Client(transport=httpx2.MockTransport(handler))
    with pytest.raises(NotificationDeliveryError) as exc:
        send_telegram("42", "alerta", settings=_settings(), client=client)
    assert "bot-secret" not in str(exc.value)


def test_send_telegram_transport_error_is_sanitized():
    def handler(request):
        raise httpx2.ConnectError("offline")

    client = httpx2.Client(transport=httpx2.MockTransport(handler))
    with pytest.raises(NotificationDeliveryError) as exc:
        send_telegram("42", "alerta", settings=_settings(), client=client)
    assert "bot-secret" not in str(exc.value)


def test_send_telegram_requires_token_and_chat():
    with pytest.raises(NotificationConfigurationError):
        send_telegram(
            "42", "alerta", settings=_settings(telegram_bot_token="")
        )
    with pytest.raises(NotificationConfigurationError):
        send_telegram("", "alerta", settings=_settings())


def test_send_telegram_does_not_log_bot_token(caplog):
    caplog.set_level(logging.INFO)

    def handler(request):
        return httpx2.Response(200, json={"ok": True})

    client = httpx2.Client(transport=httpx2.MockTransport(handler))
    send_telegram("42", "alerta", settings=_settings(), client=client)

    assert "bot-secret" not in caplog.text
