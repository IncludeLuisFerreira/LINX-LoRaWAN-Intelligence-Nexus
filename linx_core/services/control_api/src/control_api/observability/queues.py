"""Mapeamento de filas RabbitMQ -> AppId/TenantId via Management API.

O RabbitMQ Management API expõe ``messages`` (depth total = ready + unacked),
``messages_ready`` e ``messages_unacknowledged``. O lag operacional é medido
por ``messages_ready`` (mensagens aguardando consumo). Não há timestamp por
mensagem: a idade só entraria via Redis se fosse realmente necessária.

Somente filas dos ``app_id`` da aplicação/tenant autenticado entram no
resultado/métricas; filas de outros tenants nunca são expostas.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from linx_shared.core.exceptions import ExternalServiceError
from linx_shared.models.application import Application
from linx_shared.models.tenant import Tenant
from linx_shared.observability.emf import EmfEmitter
from linx_shared.observability.metrics import (
    METRIC_QUEUE_DEPTH,
    METRIC_QUEUE_LAG,
    METRIC_QUEUE_READY,
    METRIC_QUEUE_UNACKED,
    SERVICE_CONTROL_API,
)
from sqlalchemy import select

logger = logging.getLogger(__name__)

TELEMETRY_QUEUE_PREFIX = "linx.telemetry"


@dataclass(frozen=True)
class TenantQueueDepth:
    """Snapshot de uma fila pertencente a um app do tenant."""

    app_id: str
    name: str
    kind: str
    depth: int
    ready: int
    unacknowledged: int
    lag: int


def _as_int(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _normalize_app_id(value: Any) -> str:
    if isinstance(value, uuid.UUID):
        return str(value)
    return str(value).strip()


def queue_kind(queue_name: str, app_id: str) -> str | None:
    """Retorna o tipo da fila se pertencer ao namespace do app, senão None."""
    base = f"{TELEMETRY_QUEUE_PREFIX}.{app_id}"
    if queue_name == base:
        return "main"
    prefix = f"{base}."
    if not queue_name.startswith(prefix):
        return None
    suffix = queue_name.removeprefix(prefix)
    if not suffix or "." in suffix:
        return None
    if suffix not in {"canonical", "edge", "dlq"}:
        return None
    return suffix


def map_tenant_queues(
    rows: Iterable[dict[str, Any]],
    app_ids: Iterable[uuid.UUID | str],
) -> list[TenantQueueDepth]:
    """Filtra/mescla as filas do Management API aos apps do tenant."""
    normalized_apps = sorted(
        {_normalize_app_id(app_id) for app_id in app_ids if str(app_id)},
        key=len,
        reverse=True,
    )
    if not normalized_apps:
        return []
    mapped: list[TenantQueueDepth] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = str(row.get("name") or "")
        if not name:
            continue
        owner: str | None = None
        kind: str | None = None
        for app_id in normalized_apps:
            candidate_kind = queue_kind(name, app_id)
            if candidate_kind is not None:
                owner = app_id
                kind = candidate_kind
                break
        if owner is None or kind is None:
            continue
        ready = _as_int(row.get("messages_ready"))
        unacked = _as_int(row.get("messages_unacknowledged"))
        raw_depth = row.get("messages")
        depth = (
            _as_int(raw_depth) if raw_depth is not None else ready + unacked
        )
        mapped.append(
            TenantQueueDepth(
                app_id=owner,
                name=name,
                kind=kind,
                depth=depth,
                ready=ready,
                unacknowledged=unacked,
                lag=ready,
            )
        )
    mapped.sort(key=lambda item: (item.app_id, item.kind, item.name))
    return mapped


def aggregate_by_app(
    queues: Iterable[TenantQueueDepth],
) -> dict[str, tuple[int, int, int, int]]:
    """Soma depth/ready/unacked/lag por AppId (dimensões fixas)."""
    totals: dict[str, list[int]] = {}
    for item in queues:
        bucket = totals.setdefault(item.app_id, [0, 0, 0, 0])
        bucket[0] += item.depth
        bucket[1] += item.ready
        bucket[2] += item.unacknowledged
        bucket[3] += item.lag
    return {
        app_id: (values[0], values[1], values[2], values[3])
        for app_id, values in totals.items()
    }


def emit_queue_metrics(
    *,
    tenant_id: uuid.UUID | str,
    queues: Iterable[TenantQueueDepth],
    emitter: EmfEmitter | None = None,
) -> None:
    """Publica EMF de fila por AppId/TenantId (nunca dimensão de fila)."""
    emitters = emitter or EmfEmitter(
        SERVICE_CONTROL_API, tenant_id=str(tenant_id)
    )
    base = emitters.with_context(tenant_id=str(tenant_id))
    for app_id, (depth, ready, unacked, lag) in aggregate_by_app(
        queues
    ).items():
        app_emitter = base.with_context(app_id=app_id)
        app_emitter.emit_metric(METRIC_QUEUE_DEPTH, depth, "Count")
        app_emitter.emit_metric(METRIC_QUEUE_READY, ready, "Count")
        app_emitter.emit_metric(METRIC_QUEUE_UNACKED, unacked, "Count")
        app_emitter.emit_metric(METRIC_QUEUE_LAG, lag, "Count")


class QueueMetricsCollector:
    """Amostra periodicamente as filas de todos os tenants (EMF).

    Sem esta amostragem, ``QueueDepth``/``QueueLag`` só seriam emitidos quando
    alguém chamasse ``GET .../observability/queues`` e o alarme de lag ficaria
    silencioso em caso de acúmulo de mensagens.
    """

    def __init__(
        self,
        *,
        session_factory: Callable[[], Any],
        rabbitmq: Any,
        interval_seconds: float = 60.0,
        emitter: EmfEmitter | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._rabbitmq = rabbitmq
        self._interval_seconds = interval_seconds
        self._emitter = emitter or EmfEmitter(SERVICE_CONTROL_API)

    def sample_once(self) -> int:
        """Coleta filas dos tenants e emite métricas; retorna nº de filas."""
        with self._session_factory() as session:
            rows = session.execute(
                select(Tenant.id, Application.id)
                .join(Application, Application.tenant_id == Tenant.id)
                .order_by(Tenant.id, Application.id)
            ).all()
        by_tenant: dict[uuid.UUID, list[uuid.UUID]] = {}
        for tenant_id, app_id in rows:
            if isinstance(tenant_id, uuid.UUID) and isinstance(
                app_id, uuid.UUID
            ):
                by_tenant.setdefault(tenant_id, []).append(app_id)
        if not by_tenant:
            return 0
        try:
            queue_rows = self._rabbitmq.list_queues()
        except ExternalServiceError as exc:
            logger.warning("amostragem de filas RabbitMQ falhou: %s", exc)
            return 0
        emitted = 0
        for tenant_id, app_ids in by_tenant.items():
            queues = map_tenant_queues(queue_rows, app_ids)
            emit_queue_metrics(
                tenant_id=tenant_id,
                queues=queues,
                emitter=self._emitter,
            )
            emitted += len(queues)
        return emitted

    async def run_forever(self, stop_event: asyncio.Event) -> None:
        """Aguarda o intervalo, amostra e repete até ``stop_event``."""
        while not stop_event.is_set():
            try:
                await asyncio.wait_for(
                    stop_event.wait(), timeout=self._interval_seconds
                )
                break
            except TimeoutError:
                pass
            try:
                await asyncio.to_thread(self.sample_once)
            except Exception:  # noqa: BLE001
                logger.exception("falha na amostragem periódica de filas")
