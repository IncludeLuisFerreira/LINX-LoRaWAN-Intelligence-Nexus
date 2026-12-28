"""Auditoria best-effort de requisições externas (#367).

As entradas são enfileiradas em memória (fila limitada) e enviadas em lote ao
``control_api``. Falha de auditoria nunca derruba a resposta: o lote é
descartado com um warning. Nunca guardamos Authorization, chave, corpo ou
headers completos — só método, path sem query, status, latência, IP e UA.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections import deque
from datetime import datetime, timezone
from typing import Any

import httpx
from fastapi import Request
from linx_shared.security.internal_signature import sign_internal_request

from integration_edge.config import settings
from integration_edge.proxy import client_ip as _client_ip

logger = logging.getLogger(__name__)

REQUEST_LOGS_PATH = "/internal/v1/api-request-logs"
MAX_USER_AGENT_LENGTH = 512


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def build_entry(
    request: Request,
    status_code: int,
    latency_ms: int,
    credential: dict[str, Any] | None,
) -> dict[str, Any]:
    """Monta a entrada saneada; path sem query e UA truncado."""
    user_agent = request.headers.get("user-agent")
    if user_agent is not None:
        user_agent = user_agent[:MAX_USER_AGENT_LENGTH]
    ip = _client_ip(request)
    entry: dict[str, Any] = {
        "method": request.method.upper(),
        "path": request.url.path.split("?", 1)[0],
        "status_code": int(status_code),
        "latency_ms": max(int(latency_ms), 0),
        "client_ip": ip,
        "user_agent": user_agent,
        "request_id": getattr(request.state, "request_id", None),
    }
    if credential is not None:
        entry["credential_id"] = (
            str(credential.get("credential_id"))
            if credential.get("credential_id")
            else None
        )
        entry["application_id"] = (
            str(credential.get("application_id"))
            if credential.get("application_id")
            else None
        )
    else:
        entry["credential_id"] = None
        entry["application_id"] = None
    return entry


class AuditQueue:
    """Fila limitada com envio em lote; nunca levanta para o chamador."""

    def __init__(
        self,
        max_size: int | None = None,
        batch_size: int | None = None,
    ) -> None:
        self._max_size = max_size or settings.audit_max_queue
        self._batch_size = batch_size or settings.audit_batch_size
        self._items: deque[dict[str, Any]] = deque(maxlen=self._max_size)

    def __len__(self) -> int:
        return len(self._items)

    def clear(self) -> None:
        self._items.clear()

    def enqueue(self, entry: dict[str, Any]) -> None:
        # deque(maxlen) descarta o item mais antigo quando está cheio.
        self._items.append(entry)

    def _drain(self) -> list[dict[str, Any]]:
        batch: list[dict[str, Any]] = []
        while self._items and len(batch) < self._batch_size:
            batch.append(self._items.popleft())
        return batch

    async def flush(self, client: httpx.AsyncClient | None = None) -> int:
        batch = self._drain()
        if not batch:
            return 0
        if client is None:
            from integration_edge.clients import get_http_client

            client = get_http_client()
        url = f"{settings.control_api_url.rstrip('/')}{REQUEST_LOGS_PATH}"
        body = json.dumps(batch, separators=(",", ":"), default=str).encode(
            "utf-8"
        )
        headers = {
            "Content-Type": "application/json",
            **sign_internal_request(
                settings.edge_service_token,
                "POST",
                REQUEST_LOGS_PATH,
                body,
            ),
        }
        try:
            response = await client.post(
                url,
                content=body,
                headers=headers,
                timeout=settings.upstream_timeout_seconds,
            )
        except httpx.HTTPError as exc:
            logger.warning(
                "api request log flush failed: %s", type(exc).__name__
            )
            return 0
        if response.status_code >= 400:
            logger.warning(
                "api request log flush rejected: %s", response.status_code
            )
            return 0
        return len(batch)

    async def run_forever(self) -> None:
        interval = settings.audit_flush_interval_seconds
        while True:
            await asyncio.sleep(interval)
            await self.flush()


audit_queue = AuditQueue()
