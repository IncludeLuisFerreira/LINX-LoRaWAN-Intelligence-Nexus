from __future__ import annotations

import logging
from typing import Any, Protocol

import httpx2
from linx_shared.core.config import require_secret

from control_api.config import ControleSettings

logger = logging.getLogger(__name__)

MIN_SERVICE_TOKEN_LENGTH = 32
_NOTIFICATIONS_PATH = "/api/v1/notifications/application"


class ApplicationNotifier(Protocol):
    def notify_application(
        self,
        *,
        application_id: str,
        action_type: str,
        message: str,
        alert_id: str | None = None,
        subject: str | None = None,
        email_to: list[str] | None = None,
        telegram_chat_ids: list[str] | None = None,
    ) -> bool: ...


def ensure_notifications_configured(settings: ControleSettings) -> None:
    """Valida o token quando o wiring de notificações está habilitado."""
    if not (settings.notifications_api_url or "").strip():
        return

    try:
        token = require_secret(
            "NOTIFICATIONS_SERVICE_TOKEN",
            settings.notifications_service_token,
            min_length=MIN_SERVICE_TOKEN_LENGTH,
        )
    except ValueError as err:
        raise RuntimeError(str(err)) from err

    others = {
        "SERVICE_TOKEN": settings.service_token,
        "PROVISIONER_SERVICE_TOKEN": settings.provisioner_service_token,
        "AGENT_REPORT_TOKEN": settings.agent_report_token,
    }
    for name, value in others.items():
        cleaned = (value or "").strip()
        if cleaned and token == cleaned:
            raise RuntimeError(
                f"NOTIFICATIONS_SERVICE_TOKEN must differ from {name}."
            )


class NotificationsClient:
    """Client HTTP interno do control_api para o notifications_api."""

    def __init__(
        self,
        base_url: str,
        service_token: str,
        timeout: float = 10.0,
        client: httpx2.Client | None = None,
    ) -> None:
        self._base_url = (base_url or "").strip().rstrip("/")
        self._service_token = (service_token or "").strip()
        self._timeout = timeout
        self._client = client or httpx2.Client(timeout=timeout)
        self._owns_client = client is None

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def notify_application(
        self,
        *,
        application_id: str,
        action_type: str,
        message: str,
        alert_id: str | None = None,
        subject: str | None = None,
        email_to: list[str] | None = None,
        telegram_chat_ids: list[str] | None = None,
    ) -> bool:
        if not self._base_url or not self._service_token:
            logger.warning(
                "notifications client disabled application_id=%s",
                application_id,
            )
            return False

        payload: dict[str, Any] = {
            "application_id": application_id,
            "action_type": action_type,
            "message": message,
        }
        if alert_id is not None:
            payload["alert_id"] = alert_id
        if subject is not None:
            payload["subject"] = subject
        if email_to:
            payload["email_to"] = email_to
        if telegram_chat_ids:
            payload["telegram_chat_ids"] = telegram_chat_ids

        try:
            response = self._client.post(
                f"{self._base_url}{_NOTIFICATIONS_PATH}",
                json=payload,
                headers={"Authorization": f"Bearer {self._service_token}"},
                timeout=self._timeout,
            )
        except httpx2.HTTPError as exc:
            logger.warning(
                "notifications request failed application_id=%s "
                "alert_id=%s action_type=%s error=%s",
                application_id,
                alert_id,
                action_type,
                type(exc).__name__,
            )
            return False

        if response.status_code >= 400:
            logger.warning(
                "notifications request rejected application_id=%s "
                "alert_id=%s action_type=%s status=%s",
                application_id,
                alert_id,
                action_type,
                response.status_code,
            )
            return False

        try:
            body = response.json()
        except ValueError:
            logger.warning(
                "notifications returned invalid json application_id=%s "
                "alert_id=%s",
                application_id,
                alert_id,
            )
            return False

        delivered = bool(
            isinstance(body, dict) and body.get("delivered") is True
        )
        logger.info(
            "notifications response application_id=%s alert_id=%s "
            "action_type=%s delivered=%s",
            application_id,
            alert_id,
            action_type,
            delivered,
        )
        return delivered
