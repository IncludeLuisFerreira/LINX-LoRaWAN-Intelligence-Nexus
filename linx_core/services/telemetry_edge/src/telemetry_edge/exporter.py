"""Exportação HTTP de telemetria para boards externos.

O LINX continua sendo o store/fonte da verdade. Este exporter é opcional:
quando ``TELEMETRY_EXPORT_URL`` está vazio, nada é enviado.

Formatos:
- ``generic``: envia o envelope LINX (app_id, dev_eui, event_type,
  payload, timestamp, rssi, snr).
- ``thingsboard``: envia para a API de telemetria por device do
  ThingsBoard, usando ``TELEMETRY_EXPORT_DEVICE_TOKENS`` para mapear
  ``dev_eui`` -> access token.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import httpx

from telemetry_edge.models import TelemetryItem

logger = logging.getLogger(__name__)

_PROVENANCE_KEYS = {"payload_raw", "provider", "network_connection_id"}


def _json_object(value: str, name: str) -> dict[str, Any]:
    try:
        parsed = json.loads(value or "{}")
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a JSON object") from exc
    if not isinstance(parsed, dict):
        raise ValueError(f"{name} must be a JSON object")
    return parsed


class TelemetryExporter:
    """Fila assíncrona com retry para um sink HTTP configurável."""

    def __init__(
        self,
        settings: Any,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._url = str(settings.telemetry_export_url or "").strip()
        self._format = str(settings.telemetry_export_format or "generic")
        if self._format not in {"generic", "thingsboard"}:
            raise ValueError(
                "TELEMETRY_EXPORT_FORMAT must be 'generic' or 'thingsboard'"
            )
        self._headers = _json_object(
            settings.telemetry_export_headers,
            "TELEMETRY_EXPORT_HEADERS",
        )
        self._device_tokens = _json_object(
            settings.telemetry_export_device_tokens,
            "TELEMETRY_EXPORT_DEVICE_TOKENS",
        )
        self._timeout = float(settings.telemetry_export_timeout_seconds)
        self._attempts = max(1, int(settings.telemetry_export_retry_attempts))
        self._backoff = float(settings.telemetry_export_retry_backoff_seconds)
        self._queue: asyncio.Queue[tuple[str, TelemetryItem]] = asyncio.Queue(
            maxsize=int(settings.telemetry_export_queue_size)
        )
        self._client = httpx.AsyncClient(
            transport=transport,
            timeout=self._timeout,
        )
        self._task: asyncio.Task[None] | None = None

    @property
    def enabled(self) -> bool:
        return bool(self._url)

    async def start(self) -> None:
        if not self.enabled or self._task is not None:
            return
        self._task = asyncio.create_task(
            self._run(), name="telemetry-edge-exporter"
        )

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
        await self._client.aclose()

    async def publish(self, app_id: str, item: TelemetryItem) -> None:
        if not self.enabled:
            return
        try:
            self._queue.put_nowait((app_id, item))
        except asyncio.QueueFull:
            logger.warning(
                "fila de exportação cheia; evento descartado app_id=%s "
                "dev_eui=%s",
                app_id,
                item.dev_eui,
            )

    def build_target(
        self, app_id: str, item: TelemetryItem
    ) -> tuple[str, dict[str, Any]] | None:
        """Monta URL e corpo; ``None`` significa evento ignorado."""
        if self._format == "generic":
            return self._url, {"app_id": app_id, **item.to_dict()}

        token = self._device_tokens.get(item.dev_eui.lower())
        if not token:
            logger.warning(
                "sem token ThingsBoard para dev_eui=%s; evento ignorado",
                item.dev_eui,
            )
            return None
        values = {
            key: value
            for key, value in item.payload.items()
            if key not in _PROVENANCE_KEYS
        }
        if item.rssi is not None:
            values["rssi"] = item.rssi
        if item.snr is not None:
            values["snr"] = item.snr
        url = f"{self._url.rstrip('/')}/api/v1/{token}/telemetry"
        return url, {
            "ts": int(item.timestamp.timestamp() * 1000),
            "values": values,
        }

    async def send_once(self, app_id: str, item: TelemetryItem) -> bool:
        if not self.enabled:
            return False
        target = self.build_target(app_id, item)
        if target is None:
            return False
        url, body = target
        for attempt in range(1, self._attempts + 1):
            try:
                response = await self._client.post(
                    url,
                    json=body,
                    headers={
                        "Content-Type": "application/json",
                        **self._headers,
                    },
                )
                if response.status_code < 400:
                    return True
                logger.warning(
                    "exportação rejeitada status=%s attempt=%s dev_eui=%s",
                    response.status_code,
                    attempt,
                    item.dev_eui,
                )
            except httpx.HTTPError as exc:
                logger.warning(
                    "exportação falhou attempt=%s dev_eui=%s: %s",
                    attempt,
                    item.dev_eui,
                    exc,
                )
            if attempt < self._attempts:
                await asyncio.sleep(self._backoff * attempt)
        return False

    async def _run(self) -> None:
        while True:
            app_id, item = await self._queue.get()
            try:
                await self.send_once(app_id, item)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                logger.exception(
                    "erro inesperado na exportação app_id=%s dev_eui=%s",
                    app_id,
                    item.dev_eui,
                )
            finally:
                self._queue.task_done()
