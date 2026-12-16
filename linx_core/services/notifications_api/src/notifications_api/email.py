from __future__ import annotations

import logging
import smtplib
from collections.abc import Callable
from email.message import EmailMessage

from notifications_api.config import (
    NotificationSettings,
)
from notifications_api.config import settings as default_settings
from notifications_api.exceptions import (
    NotificationConfigurationError,
    NotificationDeliveryError,
)

logger = logging.getLogger(__name__)


def _normalize_recipients(to: str | list[str]) -> list[str]:
    raw = [to] if isinstance(to, str) else list(to)
    recipients: list[str] = []
    for item in raw:
        address = str(item).strip()
        if address and address not in recipients:
            recipients.append(address)
    return recipients


def send_email(
    to: str | list[str],
    subject: str,
    body: str,
    *,
    settings: NotificationSettings | None = None,
    smtp_factory: Callable[..., smtplib.SMTP] | None = None,
) -> None:
    """Envia um e-mail de texto via SMTP com STARTTLS ou TLS implícito."""
    app_settings = settings or default_settings

    recipients = _normalize_recipients(to)
    if not recipients:
        raise NotificationConfigurationError(
            "email", "at least one e-mail recipient is required"
        )
    if not app_settings.smtp_host.strip():
        raise NotificationConfigurationError(
            "email", "SMTP_HOST is not configured"
        )
    if not app_settings.smtp_from.strip():
        raise NotificationConfigurationError(
            "email", "SMTP_FROM is not configured"
        )

    message = EmailMessage()
    message["From"] = app_settings.smtp_from
    message["To"] = ", ".join(recipients)
    message["Subject"] = subject
    message.set_content(body)

    smtp_class = smtplib.SMTP_SSL if app_settings.smtp_ssl else smtplib.SMTP
    factory = smtp_factory or smtp_class
    try:
        with factory(
            app_settings.smtp_host,
            app_settings.smtp_port,
            timeout=app_settings.smtp_timeout_seconds,
        ) as smtp:
            if app_settings.smtp_starttls and not app_settings.smtp_ssl:
                smtp.starttls()
            if app_settings.smtp_user:
                smtp.login(app_settings.smtp_user, app_settings.smtp_password)
            refused = smtp.send_message(message)
    except (smtplib.SMTPException, OSError) as exc:
        error_name = type(exc).__name__
        detail = " ".join(str(exc).split())[:300]
        logger.warning(
            "email delivery failed recipients=%s error=%s detail=%s",
            len(recipients),
            error_name,
            detail,
        )
        raise NotificationDeliveryError(
            "email", f"request failed ({error_name})"
        ) from None

    if refused:
        details = [
            f"{address}: {' '.join(str(response).split())[:200]}"
            for address, response in refused.items()
        ]
        logger.warning(
            "email partial delivery recipients=%s refused=%s detail=%s",
            len(recipients),
            len(refused),
            "; ".join(details)[:500],
        )

    logger.info("email message sent recipients=%s", len(recipients))
