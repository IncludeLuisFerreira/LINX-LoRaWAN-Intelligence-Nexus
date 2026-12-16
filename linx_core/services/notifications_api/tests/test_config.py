import pytest

from notifications_api.config import NotificationSettings


def test_defaults_and_service_token(monkeypatch):
    monkeypatch.setenv("NOTIFICATIONS_SERVICE_TOKEN", "t" * 32)
    settings = NotificationSettings(_env_file=None)
    assert settings.smtp_port == 587
    assert settings.smtp_starttls is True
    assert settings.smtp_ssl is False
    assert settings.telegram_timeout_seconds == 8.0
    assert settings.smtp_timeout_seconds == 8.0
    assert settings.notification_apps == {}


def test_smtp_use_tls_alias_maps_to_starttls(monkeypatch):
    monkeypatch.setenv("NOTIFICATIONS_SERVICE_TOKEN", "t" * 32)
    monkeypatch.delenv("SMTP_STARTTLS", raising=False)
    monkeypatch.setenv("SMTP_USE_TLS", "false")
    settings = NotificationSettings(_env_file=None)
    assert settings.smtp_starttls is False


def test_smtp_starttls_and_ssl_aliases(monkeypatch):
    monkeypatch.setenv("NOTIFICATIONS_SERVICE_TOKEN", "t" * 32)
    monkeypatch.delenv("SMTP_USE_TLS", raising=False)
    monkeypatch.delenv("SMTP_USE_SSL", raising=False)
    monkeypatch.setenv("SMTP_STARTTLS", "false")
    monkeypatch.setenv("SMTP_SSL", "true")
    settings = NotificationSettings(_env_file=None)
    assert settings.smtp_starttls is False
    assert settings.smtp_ssl is True


def test_parses_notification_apps_json(monkeypatch):
    monkeypatch.setenv("NOTIFICATIONS_SERVICE_TOKEN", "t" * 32)
    monkeypatch.setenv(
        "NOTIFICATION_APPS",
        '{"app-1":{"channels":["telegram"],"telegram_chat_id":"42"}}',
    )
    settings = NotificationSettings(_env_file=None)
    assert settings.notification_apps["app-1"].telegram_chat_id == "42"


def test_missing_channel_credentials_do_not_break_startup(monkeypatch):
    monkeypatch.setenv("NOTIFICATIONS_SERVICE_TOKEN", "t" * 32)
    monkeypatch.setenv("NOTIFICATION_APPS", '{"app-1":{"channels":["email"]}}')
    settings = NotificationSettings(_env_file=None)
    assert settings.smtp_host == ""


def test_rejects_short_service_token(monkeypatch):
    monkeypatch.setenv("NOTIFICATIONS_SERVICE_TOKEN", "short")
    with pytest.raises(ValueError, match="at least 32"):
        NotificationSettings(_env_file=None)
