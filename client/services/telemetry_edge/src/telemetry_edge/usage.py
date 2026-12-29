"""Callback best-effort de uso de webhooks para o control_api (#457).

Cada entrega de webhook criada (não cada retry) gera um evento estável
``webhook_delivery:<app>:<webhook>:<event>`` com métrica
``webhook_deliveries``. O ``control_api`` aplica o delta somente depois de
um claim único em ``usage_event``; retries do callback são idempotentes.
"""

from __future__ import annotations

import logging
import uuid
from typing import Protocol
from urllib.parse import quote

import httpx

from telemetry_edge.config import ConsumerSettings

logger = logging.getLogger(__name__)

EDGE_SERVICE_TOKEN_HEADER = "X-Edge-Service-Token"
APP_ID_HEADER = "X-Linx-App-Id"
USAGE_EVENTS_PATH = "/internal/v1/applications/{app_id}/usage-events"
METRIC_WEBHOOK_DELIVERIES = "webhook_deliveries"


class UsageReporter(Protocol):
    async def report_delivery_created(
        self,
        *,
        application_id: uuid.UUID | str,
        webhook_id: uuid.UUID | str,
        event_id: uuid.UUID | str,
    ) -> None:
        """Reporta a criação de uma entrega de webhook."""

    async def close(self) -> None:
        """Libera recursos do reporter."""


def delivery_usage_event_id(
    application_id: uuid.UUID | str,
    webhook_id: uuid.UUID | str,
    event_id: uuid.UUID | str,
) -> str:
    """Chave estável/idempotente da entrega criada (não muda no retry)."""
    return f"webhook_delivery:{application_id}:{webhook_id}:{event_id}"


class HttpUsageReporter:
    """Envia o evento de uso ao ``control_api`` pelo endpoint interno."""

    def __init__(
        self,
        app_settings: ConsumerSettings,
        *,
        client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 2.0,
    ) -> None:
        self._settings = app_settings
        self._client = client
        self._owns_client = client is None
        self._timeout = max(0.1, float(timeout_seconds))

    def _url(self, app_id: str) -> str:
        base = self._settings.control_api_url.rstrip("/")
        path = USAGE_EVENTS_PATH.format(app_id=quote(app_id, safe=""))
        return f"{base}{path}"

    def _headers(self, app_id: str) -> dict[str, str]:
        return {
            EDGE_SERVICE_TOKEN_HEADER: self._settings.app_service_token,
            APP_ID_HEADER: app_id,
        }

    def _http_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self._timeout)
        return self._client

    async def report_delivery_created(
        self,
        *,
        application_id: uuid.UUID | str,
        webhook_id: uuid.UUID | str,
        event_id: uuid.UUID | str,
    ) -> None:
        app_id = str(application_id)
        event_key = delivery_usage_event_id(app_id, webhook_id, event_id)
        try:
            response = await self._http_client().post(
                self._url(app_id),
                headers=self._headers(app_id),
                json={
                    "event_id": event_key[:200],
                    "metric": METRIC_WEBHOOK_DELIVERIES,
                    "delta": 1,
                },
            )
            if response.status_code not in (200, 202):
                logger.warning(
                    "usage.report_rejected app_id=%s status=%s",
                    app_id,
                    response.status_code,
                )
        except Exception as exc:  # noqa: BLE001 - callback best-effort
            logger.warning(
                "usage.report_failed app_id=%s event_id=%s error=%s",
                app_id,
                event_key,
                type(exc).__name__,
            )

    async def close(self) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None
