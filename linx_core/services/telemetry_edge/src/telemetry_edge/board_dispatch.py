"""Cache, dispatcher e workers das integrações de board (#TBD)."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import asdict, replace
from typing import Any

from telemetry_edge.board_delivery import BoardDeliveryService
from telemetry_edge.board_retry import BoardRetryEntry, RedisBoardRetryQueue
from telemetry_edge.boards.base import (
    BoardAdapter,
    BoardIntegrationRuntime,
)
from telemetry_edge.boards.contract import OutboundTelemetry, build_outbound
from telemetry_edge.boards.registry import adapter_for
from telemetry_edge.fanout import BOARD_QUEUE_PREFIX
from telemetry_edge.models import TelemetryItem
from telemetry_edge.webhook_dispatch import event_identity

logger = logging.getLogger(__name__)


class IntegrationCache:
    """Cache curto das integrações habilitadas por aplicação."""

    def __init__(
        self,
        repository,
        *,
        ttl_seconds: float = 30.0,
        clock=time.monotonic,
    ) -> None:
        self._repository = repository
        self._ttl = max(ttl_seconds, 0.0)
        self._clock = clock
        self._cache: dict[str, tuple[float, list[BoardIntegrationRuntime]]] = (
            {}
        )

    async def enabled(self, app_id: str) -> list[BoardIntegrationRuntime]:
        """Integrações habilitadas da app; vazio para app inválida."""
        try:
            application_id = uuid.UUID(str(app_id))
        except (TypeError, ValueError):
            logger.warning("board.invalid_app_id app_id=%r", app_id)
            return []

        key = str(application_id)
        now = self._clock()
        cached = self._cache.get(key)
        if cached is not None and cached[0] > now:
            return cached[1]

        runtimes = [
            runtime
            for runtime in await self._repository.list_enabled(application_id)
            if runtime.enabled
        ]
        self._cache[key] = (now + self._ttl, runtimes)
        return runtimes

    async def get(
        self, integration_id: uuid.UUID
    ) -> BoardIntegrationRuntime | None:
        return await self._repository.get(integration_id)


def _accepts(runtime: BoardIntegrationRuntime, event_type: str) -> bool:
    events = runtime.config.get("events")
    if not isinstance(events, list) or not events:
        events = ["up"]
    return "*" in events or event_type in events


class BoardDispatcher:
    """Transforma eventos e entrega às integrações da aplicação."""

    def __init__(
        self,
        cache: IntegrationCache,
        adapters: dict[str, BoardAdapter],
        deliveries: BoardDeliveryService,
        retry_queue: RedisBoardRetryQueue | None = None,
    ) -> None:
        self._cache = cache
        self._adapters = adapters
        self._deliveries = deliveries
        self._retry_queue = retry_queue

    async def dispatch(self, app_id: str, event: dict[str, Any]) -> int:
        """Entrega um único evento; atalho para ``dispatch_many``."""
        return await self.dispatch_many(app_id, [event])

    async def dispatch_many(
        self, app_id: str, events: list[dict[str, Any]]
    ) -> int:
        """Agrupa eventos por device e envia um lote por integração."""
        try:
            application_id = uuid.UUID(str(app_id))
        except (TypeError, ValueError):
            logger.warning("board.invalid_app_id app_id=%r", app_id)
            return 0

        parsed: list[tuple[uuid.UUID, str, TelemetryItem]] = []
        for event in events:
            event_type = str(event.get("event_type") or "").strip()
            if not event_type:
                continue
            try:
                item = TelemetryItem.from_dict(event)
            except (KeyError, TypeError, ValueError) as exc:
                logger.warning("board.invalid_event erro=%s", exc)
                continue
            parsed.append(
                (
                    event_identity(str(application_id), event),
                    event_type,
                    item,
                )
            )

        sent = 0
        for runtime in await self._cache.enabled(str(application_id)):
            if runtime.application_id != application_id:
                continue
            groups: dict[
                str, list[tuple[uuid.UUID, str, OutboundTelemetry]]
            ] = {}
            for event_id, event_type, item in parsed:
                if not _accepts(runtime, event_type):
                    continue
                device_map = runtime.config.get("device_map") or {}
                outbound = build_outbound(
                    item,
                    device_name=device_map.get(item.dev_eui),
                    send_radio=bool(runtime.config.get("send_radio", True)),
                )
                if outbound is None:
                    logger.info(
                        "board.event_skipped integration_id=%s "
                        "event_id=%s motivo=sem_numericos",
                        runtime.id,
                        event_id,
                    )
                    continue
                tokens = runtime.credentials.get("device_tokens") or {}
                if not tokens.get(outbound.device_name):
                    logger.warning(
                        "board.device_unmapped integration_id=%s device=%s",
                        runtime.id,
                        outbound.device_name,
                    )
                    continue
                outbound = replace(
                    outbound, app_id=str(runtime.application_id)
                )
                groups.setdefault(outbound.device_name, []).append(
                    (event_id, event_type, outbound)
                )

            for entries in groups.values():
                try:
                    sent += await self._send_group(runtime, entries)
                except Exception as exc:  # noqa: BLE001
                    logger.error(
                        "board.dispatch_failed integration_id=%s erro=%s",
                        runtime.id,
                        exc,
                    )
        return sent

    async def _send_group(
        self,
        runtime: BoardIntegrationRuntime,
        entries: list[tuple[uuid.UUID, str, OutboundTelemetry]],
    ) -> int:
        adapter = self._adapters.get(runtime.kind) or adapter_for(runtime.kind)
        pending: list[tuple[Any, uuid.UUID, OutboundTelemetry]] = []
        for event_id, event_type, outbound in entries:
            record = await self._deliveries.begin(
                runtime.id,
                runtime.application_id,
                event_id,
                event_type,
            )
            if record.status in ("success", "dead"):
                continue
            pending.append((record, event_id, outbound))

        if not pending:
            return 0

        result = await adapter.send(
            runtime, [outbound for _, _, outbound in pending]
        )
        failed = None
        for record, _, _ in pending:
            record = await self._deliveries.finish(record, result)
            if (
                record.status == "failed"
                and record.next_attempt_at is not None
            ):
                failed = (record, record.next_attempt_at)

        if failed is not None and self._retry_queue is not None:
            failed_record, next_attempt_at = failed
            await self._schedule(
                BoardRetryEntry(
                    integration_id=runtime.id,
                    application_id=runtime.application_id,
                    device_name=pending[0][2].device_name,
                    events=[
                        {
                            "event_id": str(event_id),
                            "outbound": asdict(outbound),
                        }
                        for _, event_id, outbound in pending
                    ],
                    next_attempt_at=next_attempt_at,
                    attempts=failed_record.attempts,
                )
            )
        return 1

    async def _schedule(self, entry: BoardRetryEntry) -> None:
        retry_queue = self._retry_queue
        if retry_queue is None:
            return
        try:
            await retry_queue.schedule(entry)
        except Exception as exc:  # noqa: BLE001
            logger.error(
                "board.retry_schedule_failed integration_id=%s erro=%s",
                entry.integration_id,
                exc,
            )

    async def redeliver(self, entry: BoardRetryEntry) -> int:
        """Reenvia um lote agendado; falhas ficam isoladas por entrada."""
        runtime = await self._cache.get(entry.integration_id)
        if runtime is None or runtime.kind not in self._adapters:
            return 0
        if (
            not runtime.enabled
            or runtime.application_id != entry.application_id
        ):
            return 0

        items = [
            OutboundTelemetry(**_outbound(data))
            for data in (item.get("outbound") or {} for item in entry.events)
        ]
        if not items:
            return 0

        adapter = self._adapters[runtime.kind]
        event_ids = [uuid.UUID(str(item["event_id"])) for item in entry.events]
        pairs: list[tuple[Any, uuid.UUID, OutboundTelemetry]] = []
        for event_id, outbound in zip(event_ids, items):
            record = await self._deliveries.begin(
                runtime.id,
                runtime.application_id,
                event_id,
                outbound.event_type,
            )
            if record.status not in ("success", "dead"):
                pairs.append((record, event_id, outbound))
        if not pairs:
            return 0

        try:
            result = await adapter.send(
                runtime, [outbound for _, _, outbound in pairs]
            )
        except Exception as exc:  # noqa: BLE001
            logger.error(
                "board.redeliver_failed integration_id=%s erro=%s",
                runtime.id,
                exc,
            )
            return 0

        failed = None
        for record, _, _ in pairs:
            record = await self._deliveries.finish(record, result)
            if (
                record.status == "failed"
                and record.next_attempt_at is not None
            ):
                failed = (record, record.next_attempt_at)

        if failed is not None and self._retry_queue is not None:
            failed_record, next_attempt_at = failed
            await self._schedule(
                BoardRetryEntry(
                    integration_id=runtime.id,
                    application_id=runtime.application_id,
                    device_name=entry.device_name,
                    events=[
                        {
                            "event_id": str(event_id),
                            "outbound": asdict(outbound),
                        }
                        for _, event_id, outbound in pairs
                    ],
                    next_attempt_at=next_attempt_at,
                    attempts=failed_record.attempts,
                )
            )
        return 1


def _outbound(data: dict[str, Any]) -> dict[str, Any]:
    return {
        "app_id": data.get("app_id", ""),
        "device_name": data.get("device_name", ""),
        "event_type": data.get("event_type", "up"),
        "timestamp_ms": int(data.get("timestamp_ms", 0)),
        "values": data.get("values") or {},
        "rssi": data.get("rssi"),
        "snr": data.get("snr"),
        "envelope_id": data.get("envelope_id"),
    }


class BoardWorker:
    """Loop consumidor das listas Redis de boards."""

    def __init__(
        self,
        fanout,
        dispatcher: BoardDispatcher,
        *,
        batch_size: int = 50,
        poll_interval: float = 1.0,
    ) -> None:
        self._fanout = fanout
        self._dispatcher = dispatcher
        self._batch_size = max(batch_size, 1)
        self._poll_interval = max(poll_interval, 0.05)

    async def run_once(self) -> int:
        processed = 0
        async for queue_key in self._fanout.client.scan_iter(
            match=f"{BOARD_QUEUE_PREFIX}.*",
            count=100,
        ):
            app_id = queue_key.removeprefix(f"{BOARD_QUEUE_PREFIX}.")
            batch = []
            for _ in range(self._batch_size):
                event = await self._fanout.dequeue_board(app_id)
                if event is None:
                    break
                batch.append(event)
            if not batch:
                continue
            try:
                await self._dispatcher.dispatch_many(app_id, batch)
            except Exception as exc:  # noqa: BLE001
                logger.error(
                    "board.worker_failed app_id=%s erro=%s", app_id, exc
                )
                continue
            processed += len(batch)
        return processed

    async def run(self, stop_event: asyncio.Event | None = None) -> None:
        stop = stop_event or asyncio.Event()
        while not stop.is_set():
            try:
                processed = await self.run_once()
            except Exception as exc:  # noqa: BLE001
                logger.error("worker de boards falhou: %s", exc)
                processed = 0
            if processed == 0:
                try:
                    await asyncio.wait_for(
                        stop.wait(), timeout=self._poll_interval
                    )
                except asyncio.TimeoutError:
                    continue


class BoardRetryExecutor:
    """Drena retries vencidos e delega ao dispatcher."""

    def __init__(
        self,
        queue: RedisBoardRetryQueue,
        dispatcher: BoardDispatcher,
        *,
        batch_size: int = 50,
        poll_interval: float = 1.0,
    ) -> None:
        self._queue = queue
        self._dispatcher = dispatcher
        self._batch_size = max(batch_size, 1)
        self._poll_interval = max(poll_interval, 0.05)

    async def run_once(self) -> int:
        entries = await self._queue.drain_due(limit=self._batch_size)
        processed = 0
        for entry in entries:
            try:
                await self._dispatcher.redeliver(entry)
            except Exception as exc:  # noqa: BLE001
                logger.error(
                    "board.retry_failed integration_id=%s erro=%s",
                    entry.integration_id,
                    exc,
                )
                continue
            processed += 1
        return processed

    async def run(self, stop_event: asyncio.Event | None = None) -> None:
        stop = stop_event or asyncio.Event()
        while not stop.is_set():
            try:
                processed = await self.run_once()
            except Exception as exc:  # noqa: BLE001
                logger.error("executor de retries de boards falhou: %s", exc)
                processed = 0
            if processed == 0:
                try:
                    await asyncio.wait_for(
                        stop.wait(), timeout=self._poll_interval
                    )
                except asyncio.TimeoutError:
                    continue
