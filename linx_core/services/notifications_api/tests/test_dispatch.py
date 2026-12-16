import logging
import threading

from notifications_api.config import NotificationSettings
from notifications_api.dispatch import (
    ChannelResult,
    notify_application,
    resolve_notification_target,
)
from notifications_api.exceptions import NotificationDeliveryError


def _settings(**overrides):
    base = dict(notifications_service_token="t" * 32)
    base.update(overrides)
    return NotificationSettings(_env_file=None, **base)


def test_action_type_selects_single_channel_and_app_destination():
    settings = _settings(
        notification_apps={
            "app-1": {
                "channels": ["telegram", "email"],
                "telegram_chat_id": "42",
                "email_to": ["a@test"],
            }
        }
    )
    target = resolve_notification_target("app-1", "telegram", settings)
    assert target.channels == ("telegram",)
    assert target.telegram_chat_id == "42"
    assert target.blocked_reason is None


def test_missing_app_falls_back_to_global_destinations():
    settings = _settings(
        telegram_default_chat_id="99",
        notification_default_email_to=["ops@test"],
    )
    target = resolve_notification_target("missing", "email", settings)
    assert target.channels == ("email",)
    assert target.email_to == ("ops@test",)


def test_default_channels_respect_app_allow_list():
    settings = _settings(
        notification_default_channels=["telegram", "email"],
        notification_apps={
            "app-1": {"channels": ["telegram"], "telegram_chat_id": "42"}
        },
    )
    target = resolve_notification_target("app-1", None, settings)
    assert target.channels == ("telegram",)


def test_app_allow_list_blocks_channel():
    settings = _settings(
        notification_apps={
            "app-1": {"channels": ["telegram"], "telegram_chat_id": "42"}
        }
    )
    target = resolve_notification_target("app-1", "email", settings)
    assert target.channels == ("email",)
    assert target.blocked_reason is not None


def test_blocked_channel_returns_error_without_sending():
    calls = []

    settings = _settings(
        notification_apps={
            "app-1": {"channels": ["telegram"], "telegram_chat_id": "42"}
        }
    )
    result = notify_application(
        "app-1",
        "alerta",
        action_type="email",
        settings=settings,
        telegram_sender=lambda **kwargs: calls.append("telegram"),
        email_sender=lambda **kwargs: calls.append("email"),
    )
    assert calls == []
    assert result.delivered is False
    assert result.results[0].channel == "email"
    assert result.results[0].ok is False


def test_dispatch_keeps_going_when_one_channel_fails():
    calls = []

    def telegram_ok(**kwargs):
        calls.append("telegram")

    def email_fail(**kwargs):
        calls.append("email")
        raise NotificationDeliveryError("email", "smtp down")

    settings = _settings(
        notification_default_channels=["telegram", "email"],
        telegram_default_chat_id="42",
        notification_default_email_to=["a@test"],
    )
    result = notify_application(
        "app-1",
        "alerta",
        settings=settings,
        telegram_sender=telegram_ok,
        email_sender=email_fail,
    )
    assert result.delivered is True
    assert sorted(calls) == ["email", "telegram"]
    assert {r.channel: r.ok for r in result.results} == {
        "telegram": True,
        "email": False,
    }


def test_dispatch_runs_channels_in_parallel():
    barrier = threading.Barrier(2, timeout=2)

    def telegram_ok(**kwargs):
        barrier.wait()

    def email_ok(**kwargs):
        barrier.wait()

    settings = _settings(
        notification_default_channels=["telegram", "email"],
        telegram_default_chat_id="42",
        notification_default_email_to=["a@test"],
    )
    result = notify_application(
        "app-1",
        "alerta",
        settings=settings,
        telegram_sender=telegram_ok,
        email_sender=email_ok,
    )
    assert result.delivered is True
    assert all(item.ok for item in result.results)


def test_dispatch_without_channels_returns_empty_result():
    settings = _settings()
    result = notify_application("app-1", "alerta", settings=settings)
    assert result.delivered is False
    assert result.results == []
    assert isinstance(result.results, list)


def test_dispatch_delivers_to_every_telegram_chat():
    calls = []

    def telegram_ok(**kwargs):
        calls.append(kwargs["chat_id"])

    settings = _settings(notification_default_channels=["telegram"])
    result = notify_application(
        "app-1",
        "alerta",
        settings=settings,
        telegram_chat_ids=["1", "2", "-1003"],
        telegram_sender=telegram_ok,
        email_sender=lambda **kwargs: None,
    )

    assert sorted(calls) == sorted(["1", "2", "-1003"])
    assert result.delivered is True
    assert result.results[0].ok is True


def test_dispatch_delivers_to_every_email_recipient():
    captured = {}

    def email_ok(**kwargs):
        captured["to"] = kwargs["to"]

    settings = _settings(notification_default_channels=["email"])
    result = notify_application(
        "app-1",
        "alerta",
        settings=settings,
        email_to=["a@test", "b@test"],
        telegram_sender=lambda **kwargs: None,
        email_sender=email_ok,
    )

    assert captured["to"] == ["a@test", "b@test"]
    assert result.delivered is True
    assert result.results[0].ok is True


def test_dispatch_continues_after_one_telegram_chat_fails():
    calls = []

    def telegram_sender(**kwargs):
        chat_id = kwargs["chat_id"]
        calls.append(chat_id)
        if chat_id == "bad":
            raise NotificationDeliveryError("telegram", "chat not found")

    settings = _settings(notification_default_channels=["telegram"])
    result = notify_application(
        "app-1",
        "alerta",
        settings=settings,
        telegram_chat_ids=["1", "bad", "2"],
        telegram_sender=telegram_sender,
        email_sender=lambda **kwargs: None,
    )

    assert sorted(calls) == sorted(["1", "bad", "2"])
    assert result.delivered is True
    assert result.results[0].ok is True


def test_dispatch_sends_telegram_chats_in_parallel():
    barrier = threading.Barrier(2, timeout=2)

    def telegram_ok(**kwargs):
        barrier.wait()

    settings = _settings(notification_default_channels=["telegram"])
    result = notify_application(
        "app-1",
        "alerta",
        settings=settings,
        telegram_chat_ids=["1", "2"],
        telegram_sender=telegram_ok,
        email_sender=lambda **kwargs: None,
    )

    assert result.delivered is True
    assert result.results[0].ok is True


def test_unexpected_telegram_error_is_isolated(caplog):
    caplog.set_level(logging.ERROR)

    def telegram_sender(**kwargs):
        if kwargs["chat_id"] == "boom":
            raise RuntimeError("kaboom")

    settings = _settings(notification_default_channels=["telegram"])
    result = notify_application(
        "app-1",
        "alerta",
        settings=settings,
        telegram_chat_ids=["boom", "ok"],
        telegram_sender=telegram_sender,
        email_sender=lambda **kwargs: None,
    )

    assert result.delivered is True
    assert result.results[0].ok is True
    assert "telegram recipient crashed chat_id=boom" in caplog.text
    assert "RuntimeError" in caplog.text


def test_partial_telegram_failure_is_logged(caplog):
    caplog.set_level(logging.WARNING)

    def telegram_sender(**kwargs):
        if kwargs["chat_id"] == "bad":
            raise NotificationDeliveryError("telegram", "chat not found")

    settings = _settings(notification_default_channels=["telegram"])
    notify_application(
        "app-1",
        "alerta",
        settings=settings,
        telegram_chat_ids=["1", "bad"],
        telegram_sender=telegram_sender,
        email_sender=lambda **kwargs: None,
    )

    assert "telegram recipient failed chat_id=bad" in caplog.text
    assert "chat not found" in caplog.text
    assert "telegram partial delivery delivered=1 failed=1" in caplog.text


def test_dispatch_fails_telegram_when_all_chats_fail():
    def telegram_sender(**kwargs):
        raise NotificationDeliveryError(
            "telegram", f"chat {kwargs['chat_id']} not found"
        )

    settings = _settings(notification_default_channels=["telegram"])
    result = notify_application(
        "app-1",
        "alerta",
        settings=settings,
        telegram_chat_ids=["1", "2"],
        telegram_sender=telegram_sender,
        email_sender=lambda **kwargs: None,
    )

    assert result.delivered is False
    assert result.results[0].ok is False
    assert "chat 1 not found" in result.results[0].error
    assert "chat 2 not found" in result.results[0].error


def test_channel_result_is_serializable():
    result = ChannelResult("telegram", True)
    assert result.channel == "telegram"
    assert result.ok is True
    assert result.error is None
