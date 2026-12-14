"""Adaptador ThingsBoard via Device HTTP API.

A Gateway API do ThingsBoard é MQTT-only; o transporte HTTP disponível é a
Device HTTP API, autenticada pelo access token do próprio device. O token de
cada ``dev_eui`` vem da integração e nunca aparece em logs.
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

from telemetry_edge.boards.base import (
    BoardIntegrationRuntime,
    BoardSendResult,
)
from telemetry_edge.boards.contract import OutboundTelemetry

logger = logging.getLogger(__name__)

MAX_ERROR_LENGTH = 512


class ThingsBoardAdapter:
    kind = "thingsboard"

    def __init__(
        self,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 10.0,
    ) -> None:
        self.timeout = timeout
        self._client = httpx.AsyncClient(
            transport=transport,
            timeout=timeout,
        )

    async def close(self) -> None:
        await self._client.aclose()

    def _token(
        self, integration: BoardIntegrationRuntime, device: str
    ) -> str | None:
        tokens: dict[str, Any] = (
            integration.credentials.get("device_tokens") or {}
        )
        token = tokens.get(device)
        return str(token) if token else None

    def _error(self, exc: Exception, token: str | None) -> str:
        text = f"{exc.__class__.__name__}: {exc}"
        if token:
            text = text.replace(token, "***")
        return text[:MAX_ERROR_LENGTH]

    async def send(
        self,
        integration: BoardIntegrationRuntime,
        items: list[OutboundTelemetry],
    ) -> BoardSendResult:
        if not items:
            return BoardSendResult("success", 200)

        device = items[0].device_name
        token = self._token(integration, device)
        if token is None:
            logger.warning(
                "board.device_unmapped integration_id=%s device=%s",
                integration.id,
                device,
            )
            return BoardSendResult("dead", error="device_unmapped")

        base_url = str(integration.config.get("base_url") or "").rstrip("/")
        if not base_url:
            return BoardSendResult("dead", error="missing_base_url")

        body = [
            {"ts": item.timestamp_ms, "values": item.values} for item in items
        ]
        url = f"{base_url}/api/v1/{token}/telemetry"
        try:
            response = await self._client.post(url, json=body)
        except Exception as exc:  # noqa: BLE001
            return BoardSendResult(
                "retry",
                error=self._error(exc, token),
            )

        status = response.status_code
        if 200 <= status < 300:
            return BoardSendResult("success", status)
        if status in (401, 403, 404):
            return BoardSendResult("dead", status, f"HTTP {status}")
        if status == 429 or status >= 500:
            return BoardSendResult("retry", status, f"HTTP {status}")
        return BoardSendResult("dead", status, f"HTTP {status}")
