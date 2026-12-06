from __future__ import annotations

import logging

import httpx2

from notifications_api.config import (
    NotificationSettings,
)
from notifications_api.config import settings as default_settings
from notifications_api.exceptions import (
    NotificationConfigurationError,
    NotificationDeliveryError,
)

logger = logging.getLogger(__name__)


def silence_http_client_loggers() -> None:
    """Impede que httpx2/httpcore2 loguem a URL com o token do bot.

    O httpx2 loga a URL completa em INFO e o token faz parte do path. A
    função é chamada no import e novamente em ``create_app`` para sobreviver a
    reconfigurações de logging do processo.
    """
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    logging.getLogger("httpcore2").setLevel(logging.WARNING)


silence_http_client_loggers()


def _sanitize(text: str, token: str) -> str:
    if token:
        return text.replace(token, "***")
    return text


def send_telegram(
    chat_id: str,
    message: str,
    *,
    settings: NotificationSettings | None = None,
    client: httpx2.Client | None = None,
) -> None:
    """Envia uma mensagem de texto pela Telegram Bot API.

    O token faz parte do path da URL, então toda mensagem de erro é sanitizada
    antes de ser logada ou propagada.
    """
    app_settings = settings or default_settings
    token = app_settings.telegram_bot_token.strip()
    if not token:
        raise NotificationConfigurationError(
            "telegram", "TELEGRAM_BOT_TOKEN is not configured"
        )

    target = (chat_id or "").strip()
    if not target:
        raise NotificationConfigurationError(
            "telegram", "telegram_chat_id is not configured"
        )
    if not (message or "").strip():
        raise NotificationConfigurationError(
            "telegram", "message must not be empty"
        )

    timeout = app_settings.telegram_timeout_seconds
    url = (
        f"{app_settings.telegram_api_base_url.rstrip('/')}"
        f"/bot{token}/sendMessage"
    )
    payload = {"chat_id": target, "text": message}

    try:
        if client is not None:
            response = client.post(url, json=payload, timeout=timeout)
        else:
            with httpx2.Client(timeout=timeout) as http_client:
                response = http_client.post(url, json=payload)
    except httpx2.HTTPError as exc:
        message_text = _sanitize(
            f"request failed ({type(exc).__name__})", token
        )
        logger.warning(
            "telegram delivery failed chat_id=%s error=%s",
            target,
            message_text,
        )
        raise NotificationDeliveryError("telegram", message_text) from None

    if response.status_code >= 400:
        description = "request rejected"
        try:
            body = response.json()
        except ValueError:
            body = None
        if isinstance(body, dict) and body.get("description"):
            description = str(body["description"])
        message_text = _sanitize(
            f"HTTP {response.status_code}: {description}", token
        )
        logger.warning(
            "telegram delivery rejected chat_id=%s status=%s error=%s",
            target,
            response.status_code,
            message_text,
        )
        raise NotificationDeliveryError("telegram", message_text)

    try:
        body = response.json()
    except ValueError:
        body = None
    if isinstance(body, dict) and body.get("ok") is False:
        description = _sanitize(
            str(body.get("description") or "not ok"), token
        )
        logger.warning(
            "telegram delivery not ok chat_id=%s error=%s",
            target,
            description,
        )
        raise NotificationDeliveryError("telegram", description)

    logger.info("telegram message sent chat_id=%s", target)
