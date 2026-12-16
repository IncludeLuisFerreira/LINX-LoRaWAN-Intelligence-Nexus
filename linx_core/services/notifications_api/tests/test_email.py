import logging
import smtplib

import pytest

from notifications_api.config import NotificationSettings
from notifications_api.email import send_email
from notifications_api.exceptions import (
    NotificationConfigurationError,
    NotificationDeliveryError,
)


class FakeSMTP:
    instances: list["FakeSMTP"] = []

    def __init__(self, host, port, timeout=None):
        self.host = host
        self.port = port
        self.timeout = timeout
        self.started_tls = False
        self.logged_in = None
        self.sent = None
        FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def starttls(self):
        self.started_tls = True

    def login(self, user, password):
        self.logged_in = (user, password)

    def send_message(self, message):
        self.sent = message


def _settings(**overrides):
    base = dict(
        notifications_service_token="t" * 32,
        smtp_host="smtp.test",
        smtp_port=587,
        smtp_from="linx@test",
        smtp_user="user",
        smtp_password="secret",
    )
    base.update(overrides)
    return NotificationSettings(_env_file=None, **base)


def test_send_email_uses_starttls_login_and_recipients():
    FakeSMTP.instances.clear()
    send_email(
        ["a@test", "b@test"],
        "Assunto",
        "Corpo",
        settings=_settings(),
        smtp_factory=FakeSMTP,
    )
    smtp = FakeSMTP.instances[0]
    assert smtp.started_tls is True
    assert smtp.logged_in == ("user", "secret")
    assert smtp.sent["To"] == "a@test, b@test"
    assert smtp.sent["From"] == "linx@test"
    assert smtp.sent["Subject"] == "Assunto"


def test_send_email_ssl_skips_starttls():
    FakeSMTP.instances.clear()
    send_email(
        "a@test",
        "Assunto",
        "Corpo",
        settings=_settings(smtp_ssl=True, smtp_starttls=False),
        smtp_factory=FakeSMTP,
    )
    assert FakeSMTP.instances[0].started_tls is False


def test_send_email_selects_smtp_ssl_class(monkeypatch):
    FakeSMTP.instances.clear()

    class FakeSSL(FakeSMTP):
        pass

    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSSL)
    send_email(
        "a@test",
        "Assunto",
        "Corpo",
        settings=_settings(smtp_ssl=True, smtp_starttls=False),
    )
    assert FakeSMTP.instances[0].started_tls is False


def test_send_email_requires_host_and_from():
    with pytest.raises(NotificationConfigurationError):
        send_email(
            "a@test",
            "s",
            "b",
            settings=_settings(smtp_host=""),
            smtp_factory=FakeSMTP,
        )
    with pytest.raises(NotificationConfigurationError):
        send_email(
            "a@test",
            "s",
            "b",
            settings=_settings(smtp_from=""),
            smtp_factory=FakeSMTP,
        )


def test_send_email_requires_recipients():
    with pytest.raises(NotificationConfigurationError):
        send_email(
            [],
            "s",
            "b",
            settings=_settings(),
            smtp_factory=FakeSMTP,
        )


def test_send_email_smtp_error_is_delivery_error():
    class BrokenSMTP(FakeSMTP):
        def send_message(self, message):
            raise smtplib.SMTPException("boom")

    with pytest.raises(NotificationDeliveryError) as exc:
        send_email(
            "a@test",
            "s",
            "b",
            settings=_settings(),
            smtp_factory=BrokenSMTP,
        )
    assert "secret" not in str(exc.value)


def test_send_email_logs_smtp_failure_reason(caplog):
    caplog.set_level(logging.WARNING)

    class BrokenSMTP(FakeSMTP):
        def login(self, user, password):
            raise smtplib.SMTPAuthenticationError(535, b"bad credentials")

    with pytest.raises(NotificationDeliveryError):
        send_email(
            "a@test",
            "s",
            "b",
            settings=_settings(),
            smtp_factory=BrokenSMTP,
        )

    assert "SMTPAuthenticationError" in caplog.text
    assert "bad credentials" in caplog.text
    assert "secret" not in caplog.text


def test_send_email_logs_partial_recipient_refusal(caplog):
    caplog.set_level(logging.WARNING)

    class PartialSMTP(FakeSMTP):
        def send_message(self, message):
            self.sent = message
            return {"bad@test": (550, b"User unknown")}

    send_email(
        ["ok@test", "bad@test"],
        "s",
        "b",
        settings=_settings(),
        smtp_factory=PartialSMTP,
    )

    assert "email partial delivery recipients=2 refused=1" in caplog.text
    assert "bad@test" in caplog.text
    assert "550" in caplog.text
    assert "User unknown" in caplog.text
    assert "secret" not in caplog.text
