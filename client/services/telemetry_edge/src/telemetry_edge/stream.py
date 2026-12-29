"""Stream SSE e tickets efémeros do telemetry_edge do tenant (#447).

O stream lê o Redis Stream durável da app (``Fanout``). O ``id:`` SSE é o
stream ID puro do Redis; o payload ``data:`` inclui o cursor composto
``time|dev_eui|event_type`` usado no backfill do store local. Na reconexão,
``Last-Event-ID`` aceita preferencialmente um stream ID e, por compatibilidade,
o cursor legado (composto ou somente timestamp).

O replay do store corre em ordem ascendente com upper bound imutável
(watermark capturado antes de iniciar o ``XREAD``), enquanto a subscrição live
já está ativa e é bufferizada. Assim não há janela entre commit no store e
publish no stream: eventos que chegam pelo live têm precedência e o dedup é
feito por cursor e por stream ID. Eventos recuperados apenas do store (já
podados do stream) são emitidos sem ``id:``, mas com o cursor composto no
payload; nunca é inventado um stream ID inexistente. O stream Redis é um
buffer curto (``stream_maxlen``); o store é a fonte de verdade. Quando o
último ID lido ficou atrás do primeiro entry disponível (trim), emite-se
``event: gap`` e o backfill é reposto a partir do último cursor conhecido,
dentro do limite de páginas/timeout; overflow do buffer também emite gap e
liberta a subscrição.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from typing import Any, AsyncIterator, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from fastapi.responses import JSONResponse, StreamingResponse
from linx_shared.observability.emf import EmfEmitter
from linx_shared.observability.metrics import (
    METRIC_STREAM_EVENTS_SENT,
    METRIC_STREAM_GAPS,
    SERVICE_TELEMETRY_EDGE,
)

from telemetry_edge.auth import (
    Principal,
    issue_stream_ticket,
    require_read_access,
    require_stream_access,
)
from telemetry_edge.config import ConsumerSettings
from telemetry_edge.config import settings as default_settings
from telemetry_edge.fanout import (
    Fanout,
    StreamEvent,
    StreamTrimmed,
    is_stream_id,
    stream_id_key,
)
from telemetry_edge.models import TelemetryItem, parse_timestamp
from telemetry_edge.store import TelemetryStore

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Telemetry"])

SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}

Cursor = tuple[datetime, str | None, str | None]


@dataclass(frozen=True)
class ResumeToken:
    """Token de retomada: stream ID preferencial ou cursor legado."""

    kind: Literal["stream", "legacy"]
    raw: str
    stream_id: str | None = None
    cursor: Cursor | None = None

    @property
    def cursor_string(self) -> str | None:
        return _format_cursor(self.cursor) if self.cursor is not None else None


def _settings_for_request(request: Request) -> ConsumerSettings:
    configured = getattr(request.app.state, "settings", None)
    if isinstance(configured, ConsumerSettings):
        return configured
    return default_settings


def _cursor_of_item(item: TelemetryItem) -> str:
    return f"{item.timestamp.isoformat()}|{item.dev_eui}|{item.event_type}"


def _format_cursor(cursor: Cursor) -> str:
    timestamp, dev_eui, event_type = cursor
    if dev_eui is None or event_type is None:
        return timestamp.isoformat()
    return f"{timestamp.isoformat()}|{dev_eui}|{event_type}"


def _parse_cursor_value(value: str) -> Cursor:
    parts = value.split("|")
    if len(parts) == 1:
        return parse_timestamp(parts[0]), None, None
    if len(parts) != 3:
        raise ValueError(f"cursor inválido: {value!r}")
    timestamp = parse_timestamp(parts[0])
    dev_eui, event_type = parts[1], parts[2]
    if not dev_eui or not event_type:
        raise ValueError(f"cursor inválido: {value!r}")
    return timestamp, dev_eui, event_type


def _parse_legacy_cursor(value: str) -> Cursor | None:
    parts = value.split("|")
    if len(parts) not in (1, 3):
        return None
    if len(parts) == 3 and (not parts[1] or not parts[2]):
        return None
    try:
        timestamp = parse_timestamp(parts[0])
    except ValueError:
        return None
    if len(parts) == 1:
        return timestamp, None, None
    return timestamp, parts[1], parts[2]


def parse_last_event_id(value: str) -> ResumeToken:
    """Converte ``Last-Event-ID`` em stream ID ou cursor legado.

    Stream ID puro (``ms-seq``) tem precedência. O cursor legado composto
    ``time|dev_eui|event_type`` e o legado somente timestamp continuam aceites.
    Qualquer valor malformado levanta ``HTTPException 400``.
    """
    if not isinstance(value, str) or not value.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid Last-Event-ID",
        )
    cleaned = value.strip()
    if is_stream_id(cleaned):
        return ResumeToken(kind="stream", raw=cleaned, stream_id=cleaned)
    cursor = _parse_legacy_cursor(cleaned)
    if cursor is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid Last-Event-ID",
        )
    return ResumeToken(kind="legacy", raw=cleaned, cursor=cursor)


def parse_resume_token(value: str | None) -> ResumeToken | None:
    if value is None:
        return None
    return parse_last_event_id(value)


def _format_event(
    stream_id: str | None,
    item: TelemetryItem,
    app_id: str,
    cursor: str | None = None,
) -> str:
    cursor_value = cursor or _cursor_of_item(item)
    payload = {
        "app_id": app_id,
        "cursor": cursor_value,
        **item.to_dict(),
    }
    id_line = f"id: {stream_id}\n" if stream_id is not None else ""
    return (
        f"{id_line}"
        f"event: {item.event_type}\n"
        f"data: {json.dumps(payload, separators=(',', ':'), default=str)}"
        "\n\n"
    )


def _format_item(item: TelemetryItem, app_id: str) -> str:
    """Compatibilidade interna: evento sem stream ID conhecido."""
    return _format_event(None, item, app_id, _cursor_of_item(item))


def _format_gap(
    reason: Literal["trimmed", "backfill_limit"],
    *,
    last_id: str | None,
    oldest_id: str | None,
    cursor: str | None,
) -> str:
    payload = {
        "reason": reason,
        "last_id": last_id,
        "oldest_id": oldest_id,
        "cursor": cursor,
    }
    return (
        "event: gap\n"
        f"data: {json.dumps(payload, separators=(',', ':'), default=str)}"
        "\n\n"
    )


def _row_cursor(row: dict[str, Any]) -> Cursor:
    timestamp = row["time"]
    if not isinstance(timestamp, datetime):
        timestamp = parse_timestamp(timestamp)
    return timestamp, str(row["dev_eui"]), str(row["event_type"])


def _row_cursor_string(row: dict[str, Any]) -> str:
    return _format_cursor(_row_cursor(row))


def _is_after(cursor: Cursor, last: Cursor) -> bool:
    timestamp, dev_eui, event_type = cursor
    last_ts, last_dev, last_event = last
    if timestamp != last_ts:
        return timestamp > last_ts
    if last_dev is None or last_event is None:
        # Cursor legado somente timestamp é exclusivo no instante inteiro.
        return False
    if dev_eui is None or event_type is None:
        return False
    return (dev_eui, event_type) > (last_dev, last_event)


def _row_to_item(row: dict[str, Any], app_id: str) -> TelemetryItem:
    timestamp = row["time"]
    if not isinstance(timestamp, datetime):
        timestamp = parse_timestamp(timestamp)
    return TelemetryItem(
        dev_eui=str(row["dev_eui"]),
        event_type=str(row["event_type"]),
        payload=dict(row.get("payload") or {}),
        timestamp=timestamp,
        rssi=row.get("rssi"),
        snr=row.get("snr"),
    )


def _safe_event_cursor(
    event: StreamEvent,
) -> tuple[Cursor, str] | None:
    for candidate in (event.cursor, event.item.cursor):
        try:
            cursor = _parse_cursor_value(candidate)
        except ValueError:
            continue
        if cursor[1] is None or cursor[2] is None:
            # Eventos do stream usam sempre o cursor composto.
            try:
                cursor = _parse_cursor_value(event.item.cursor)
            except ValueError:
                return None
            candidate = event.item.cursor
        return cursor, candidate
    return None


async def replay_events(
    store: TelemetryStore,
    app_id: str,
    last_event_id: str,
    *,
    limit: int | None = None,
) -> list[TelemetryItem]:
    """Backfill legado paginado; o endpoint usa stream IDs."""
    token = parse_last_event_id(last_event_id)
    if token.kind != "legacy" or token.cursor is None:
        return []
    page_size = max(1, int(limit or default_settings.stream_resume_limit))
    items: list[TelemetryItem] = []
    after = _format_cursor(token.cursor)
    for _ in range(default_settings.stream_backfill_max_pages):
        rows = await store.query_ascending(
            app_id, after=after, limit=page_size
        )
        if not rows:
            break
        for row in rows:
            if row.get("app_id") != app_id:
                continue
            cursor = _row_cursor(row)
            if _is_after(cursor, token.cursor):
                items.append(_row_to_item(row, app_id))
        after = _row_cursor_string(rows[-1])
        if len(rows) < page_size:
            break
    return items


async def _collect_backfill(
    store: TelemetryStore,
    app_id: str,
    *,
    lower_cursor: Cursor,
    upper_cursor: Cursor | None,
    page_size: int,
    max_pages: int,
    timeout_seconds: float,
    overflow_check: Any,
) -> tuple[str, list[tuple[Cursor, str, TelemetryItem]]]:
    """Replay ASC paginado até ao watermark imutável, com limite e timeout."""
    after = _format_cursor(lower_cursor)
    deadline = time.monotonic() + max(0.001, float(timeout_seconds))
    collected: list[tuple[Cursor, str, TelemetryItem]] = []
    pages = 0
    exhausted = False
    while pages < max_pages:
        if overflow_check():
            return "overflow", []
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return "limit", collected
        try:
            rows = await asyncio.wait_for(
                store.query_ascending(
                    app_id,
                    after=after,
                    until=(
                        _format_cursor(upper_cursor)
                        if upper_cursor is not None
                        else None
                    ),
                    limit=page_size,
                ),
                timeout=remaining,
            )
        except asyncio.TimeoutError:
            return "limit", collected
        pages += 1
        if overflow_check():
            return "overflow", []
        if not rows:
            exhausted = True
            break
        for row in rows:
            if str(row.get("app_id")) != app_id:
                # Defesa adicional: o SQL já filtra por app_id em cada página.
                continue
            cursor = _row_cursor(row)
            cursor_str = _format_cursor(cursor)
            if not _is_after(cursor, lower_cursor):
                continue
            if upper_cursor is not None and _is_after(cursor, upper_cursor):
                continue
            collected.append((cursor, cursor_str, _row_to_item(row, app_id)))
        last_cursor = _row_cursor(rows[-1])
        after = _format_cursor(last_cursor)
        if len(rows) < page_size:
            exhausted = True
            break
        if upper_cursor is not None and not _is_after(
            upper_cursor, last_cursor
        ):
            exhausted = True
            break
    if not exhausted and pages >= max_pages:
        return "limit", collected
    return "ok", collected


def _heartbeat_seconds(
    app_settings: ConsumerSettings | None = None,
) -> float:
    configured = app_settings or default_settings
    # Evita busy-loop se alguém configurar 0 nos testes.
    return max(float(configured.stream_heartbeat_seconds), 0.01)


def _require_state(request: Request, name: str) -> Any:
    value = getattr(request.app.state, name, None)
    if value is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Telemetry backend unavailable",
        )
    return value


async def _reject_future_stream_id(
    fanout: Fanout, app_id: str, stream_id: str
) -> None:
    if stream_id == "0-0":
        return
    try:
        last = await fanout.last_entry(app_id)
    except Exception:  # noqa: BLE001
        return
    if last is not None and stream_id_key(stream_id) > stream_id_key(
        last.stream_id
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid Last-Event-ID",
        )


async def _oldest_id(fanout: Fanout, app_id: str) -> str | None:
    try:
        entry = await fanout.oldest_entry(app_id)
    except Exception:  # noqa: BLE001
        return None
    return entry.stream_id if entry is not None else None


async def event_stream(
    fanout: Fanout,
    app_id: str,
    *,
    replayed: list[TelemetryItem] | None = None,
    last_event_id: str | None = None,
    store: TelemetryStore | None = None,
    heartbeat_seconds: float | None = None,
    app_settings: ConsumerSettings | None = None,
) -> AsyncIterator[str]:
    """Gera o corpo SSE até à desconexão, coopera no replay e no live."""
    settings = app_settings or default_settings
    emitter = EmfEmitter(
        SERVICE_TELEMETRY_EDGE,
        app_id=app_id,
        tenant_id=getattr(settings, "tenant_id", "") or None,
    )

    def _record_frame(frame: str) -> None:
        if frame.startswith("event: gap"):
            emitter.emit_metric(METRIC_STREAM_GAPS, 1, "Count")
        elif frame.startswith(("id:", "event:")):
            emitter.emit_metric(METRIC_STREAM_EVENTS_SENT, 1, "Count")

    token = parse_resume_token(last_event_id)
    page_size = max(1, min(int(settings.stream_resume_limit), 1000))
    max_pages = max(1, int(settings.stream_backfill_max_pages))
    backfill_timeout = max(
        0.001, float(settings.stream_backfill_timeout_seconds)
    )
    buffer_limit = max(1, int(settings.stream_buffer_limit))
    heartbeat = heartbeat_seconds or _heartbeat_seconds(settings)

    # Watermark atómico (stream ID + cursor do payload) ANTES do XREAD.
    watermark = await fanout.last_entry(app_id)
    watermark_id = watermark.stream_id if watermark is not None else None
    watermark_cursor: Cursor | None = None
    watermark_str: str | None = None
    if watermark is not None:
        try:
            watermark_str = _parse_and_canonical(watermark)
            watermark_cursor = _parse_cursor_value(watermark_str)
        except ValueError:
            watermark_cursor = None
            watermark_str = None

    start_id: str
    lower_cursor: Cursor | None = None
    lower_str: str | None = None
    initial_gap: str | None = None
    reported_gaps: set[tuple[str, str | None]] = set()

    if token is None:
        start_id = watermark_id or "0-0"
    elif token.kind == "legacy":
        start_id = "0-0"
        lower_cursor = token.cursor
        lower_str = _format_cursor(token.cursor) if token.cursor else None
    else:
        start_id = token.stream_id or "0-0"
        if watermark_id is None:
            if start_id != "0-0":
                initial_gap = _format_gap(
                    "trimmed",
                    last_id=start_id,
                    oldest_id=None,
                    cursor=None,
                )
                reported_gaps.add((start_id, None))
                # Nunca iniciar XREAD num ID futuro com stream vazio.
                start_id = "0-0"
        elif stream_id_key(start_id) > stream_id_key(watermark_id):
            initial_gap = _format_gap(
                "trimmed",
                last_id=start_id,
                oldest_id=None,
                cursor=None,
            )
            reported_gaps.add((start_id, None))
            # ID futuro/inválido: não bloquear o XREAD à espera desse ID.
            start_id = watermark_id
        else:
            entry = await fanout.entry_by_id(app_id, start_id)
            if entry is not None:
                try:
                    lower_str = _parse_and_canonical(entry)
                    lower_cursor = _parse_cursor_value(lower_str)
                except ValueError:
                    lower_str = None
                    lower_cursor = None
            else:
                oldest = await _oldest_id(fanout, app_id)
                if oldest is None or stream_id_key(start_id) < stream_id_key(
                    oldest
                ):
                    initial_gap = _format_gap(
                        "trimmed",
                        last_id=start_id,
                        oldest_id=oldest,
                        cursor=None,
                    )
                    reported_gaps.add((start_id, oldest))

    legacy_lower = (
        token.cursor if token is not None and token.kind == "legacy" else None
    )
    seen_stream_ids: set[str] = set()
    seen_cursors: set[str] = set()
    last_id: str | None = start_id if start_id not in ("$", "0-0") else None
    last_cursor: str | None = (
        lower_str if token is not None and token.kind == "legacy" else None
    )
    overflow = False
    pump_error: BaseException | None = None
    buffer: deque[StreamEvent | StreamTrimmed] = deque()
    wakeup = asyncio.Event()

    if replayed:
        for item in replayed:
            cursor_str = _cursor_of_item(item)
            if cursor_str in seen_cursors:
                continue
            seen_cursors.add(cursor_str)
            last_cursor = cursor_str
            emitter.emit_metric(METRIC_STREAM_EVENTS_SENT, 1, "Count")
            yield _format_event(None, item, app_id, cursor_str)

    subscription = fanout.subscribe(app_id, after_id=start_id)

    async def pump() -> None:
        nonlocal overflow, pump_error
        try:
            async for update in subscription:
                if isinstance(update, StreamEvent):
                    parsed = _safe_event_cursor(update)
                    if parsed is None:
                        continue
                    cursor, cursor_str = parsed
                    if legacy_lower is not None and not _is_after(
                        cursor, legacy_lower
                    ):
                        # Descarta retido anterior ao cursor legado ANTES do
                        # limite do buffer (evita overflow artificial).
                        continue
                    if (
                        update.stream_id in seen_stream_ids
                        or cursor_str in seen_cursors
                    ):
                        continue
                if len(buffer) >= buffer_limit:
                    overflow = True
                    wakeup.set()
                    return
                buffer.append(update)
                wakeup.set()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            pump_error = exc
            logger.warning("stream pump encerrado com erro: %s", exc)
        finally:
            wakeup.set()

    pump_task = asyncio.create_task(pump())

    async def reconcile(
        lower: Cursor,
        upper: Cursor | None,
        stream_until_id: str | None = None,
    ) -> tuple[list[str], bool]:
        nonlocal last_id, last_cursor
        if store is None:
            return [], False
        status, backfill = await _collect_backfill(
            store,
            app_id,
            lower_cursor=lower,
            upper_cursor=upper,
            page_size=page_size,
            max_pages=max_pages,
            timeout_seconds=backfill_timeout,
            overflow_check=lambda: overflow,
        )
        frames: list[str] = []
        if status == "overflow":
            frames.append(
                _format_gap(
                    "backfill_limit",
                    last_id=last_id,
                    oldest_id=await _oldest_id(fanout, app_id),
                    cursor=last_cursor or _format_cursor(lower),
                )
            )
            return frames, True
        if status == "limit":
            frames.append(
                _format_gap(
                    "backfill_limit",
                    last_id=last_id,
                    oldest_id=await _oldest_id(fanout, app_id),
                    cursor=last_cursor or _format_cursor(lower),
                )
            )
            backfill = []

        retained: list[StreamEvent] = []
        if stream_until_id is not None:
            try:
                retained = await fanout.range_events(
                    app_id,
                    after_id=start_id,
                    until_id=stream_until_id,
                )
            except Exception:  # noqa: BLE001
                retained = []
        if overflow:
            frames.append(
                _format_gap(
                    "backfill_limit",
                    last_id=last_id,
                    oldest_id=await _oldest_id(fanout, app_id),
                    cursor=last_cursor or _format_cursor(lower),
                )
            )
            return frames, True
        buffered = list(buffer)
        buffer.clear()
        notices: list[StreamTrimmed] = []
        live: list[StreamEvent] = []
        for update in buffered:
            if isinstance(update, StreamTrimmed):
                notices.append(update)
            else:
                live.append(update)

        local_stream_ids: set[str] = set()
        local_cursors: set[str] = set()
        stream_clean: list[tuple[Cursor, str, str, TelemetryItem]] = []
        for event in [*retained, *live]:
            parsed = _safe_event_cursor(event)
            if parsed is None:
                continue
            cursor, cursor_str = parsed
            if legacy_lower is not None and not _is_after(
                cursor, legacy_lower
            ):
                continue
            if (
                event.stream_id in seen_stream_ids
                or event.stream_id in local_stream_ids
            ):
                continue
            if cursor_str in seen_cursors or cursor_str in local_cursors:
                continue
            local_stream_ids.add(event.stream_id)
            local_cursors.add(cursor_str)
            stream_clean.append(
                (cursor, event.stream_id, cursor_str, event.item)
            )

        live_cursors = {entry[2] for entry in stream_clean}
        merged: list[tuple[Cursor, str | None, str, TelemetryItem]] = []
        for cursor, stream_id, cursor_str, item in stream_clean:
            merged.append((cursor, stream_id, cursor_str, item))
        for cursor, cursor_str, item in backfill:
            if cursor_str in seen_cursors or cursor_str in live_cursors:
                continue
            if legacy_lower is not None and not _is_after(
                cursor, legacy_lower
            ):
                continue
            # Evento só do store: sem stream ID real; o cursor composto no
            # payload é o identificador de retoma/dedup.
            merged.append((cursor, None, cursor_str, item))
        merged.sort(key=lambda entry: (entry[0], entry[1] or ""))
        for cursor, merged_stream_id, cursor_str, item in merged:
            if (
                merged_stream_id is not None
                and merged_stream_id in seen_stream_ids
            ) or cursor_str in seen_cursors:
                continue
            if merged_stream_id is not None:
                seen_stream_ids.add(merged_stream_id)
                last_id = merged_stream_id
            seen_cursors.add(cursor_str)
            last_cursor = cursor_str
            frames.append(
                _format_event(merged_stream_id, item, app_id, cursor_str)
            )

        for notice in reversed(notices):
            buffer.appendleft(notice)
        if buffer:
            wakeup.set()
        if overflow:
            frames.append(
                _format_gap(
                    "backfill_limit",
                    last_id=last_id,
                    oldest_id=await _oldest_id(fanout, app_id),
                    cursor=last_cursor or _format_cursor(lower),
                )
            )
            return frames, True
        return frames, False

    try:
        if initial_gap is not None:
            emitter.emit_metric(METRIC_STREAM_GAPS, 1, "Count")
            yield initial_gap
        if lower_cursor is not None and store is not None:
            frames, stop = await reconcile(
                lower_cursor, watermark_cursor, watermark_id
            )
            for frame in frames:
                _record_frame(frame)
                yield frame
            if stop:
                return

        while True:
            if overflow:
                emitter.emit_metric(METRIC_STREAM_GAPS, 1, "Count")
                yield _format_gap(
                    "backfill_limit",
                    last_id=last_id,
                    oldest_id=await _oldest_id(fanout, app_id),
                    cursor=last_cursor,
                )
                return
            if buffer:
                update = buffer.popleft()
                if isinstance(update, StreamTrimmed):
                    gap_key = (update.last_id, update.oldest_id)
                    if gap_key in reported_gaps:
                        continue
                    reported_gaps.add(gap_key)
                    emitter.emit_metric(METRIC_STREAM_GAPS, 1, "Count")
                    yield _format_gap(
                        "trimmed",
                        last_id=update.last_id,
                        oldest_id=update.oldest_id,
                        cursor=last_cursor,
                    )
                    if last_cursor is not None and store is not None:
                        try:
                            lower_ct = _parse_cursor_value(last_cursor)
                        except ValueError:
                            lower_ct = None
                        if lower_ct is not None:
                            try:
                                current = await fanout.last_entry(app_id)
                            except Exception:  # noqa: BLE001
                                current = None
                            upper_str: str | None = None
                            upper_ct: Cursor | None = None
                            if current is not None:
                                try:
                                    upper_str = _parse_and_canonical(current)
                                    upper_ct = _parse_cursor_value(upper_str)
                                except ValueError:
                                    upper_str = None
                                    upper_ct = None
                            frames, stop = await reconcile(
                                lower_ct,
                                upper_ct,
                                (
                                    current.stream_id
                                    if current is not None
                                    else None
                                ),
                            )
                            for frame in frames:
                                _record_frame(frame)
                                yield frame
                            if stop:
                                return
                    continue
                event = update
                if event.stream_id in seen_stream_ids:
                    continue
                parsed = _safe_event_cursor(event)
                if parsed is None:
                    continue
                cursor, cursor_str = parsed
                if cursor_str in seen_cursors:
                    continue
                if legacy_lower is not None and not _is_after(
                    cursor, legacy_lower
                ):
                    continue
                seen_stream_ids.add(event.stream_id)
                seen_cursors.add(cursor_str)
                last_id = event.stream_id
                last_cursor = cursor_str
                emitter.emit_metric(METRIC_STREAM_EVENTS_SENT, 1, "Count")
                yield _format_event(
                    event.stream_id, event.item, app_id, cursor_str
                )
                continue
            if pump_task.done():
                break
            wakeup.clear()
            try:
                await asyncio.wait_for(wakeup.wait(), timeout=heartbeat)
            except asyncio.TimeoutError:
                yield ": ping\n\n"
    finally:
        pump_task.cancel()
        with contextlib.suppress(BaseException):
            await pump_task
        with contextlib.suppress(BaseException):
            await subscription.aclose()  # type: ignore[attr-defined]
        if pump_error is not None:
            logger.debug("stream pump error final: %r", pump_error)


def _parse_and_canonical(entry: StreamEvent) -> str:
    cursor, cursor_str = _safe_event_cursor(entry) or (None, None)
    if cursor is None or cursor_str is None:
        raise ValueError("evento sem cursor válido")
    return _format_cursor(cursor)


@router.get(
    "/apps/{app_id}/stream",
    responses={
        400: {"description": "Last-Event-ID malformado"},
        503: {"description": "Store/fan-out indisponível"},
    },
)
async def stream(
    app_id: str,
    request: Request,
    principal: Principal = Depends(require_stream_access),
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
) -> StreamingResponse:
    """SSE ao vivo por app com retoma durável.

    Cada frame normal tem ``id:`` igual ao stream ID puro do Redis Stream
    (``<ms>-<seq>``), não ao cursor do store. Eventos recuperados apenas do
    store (já podados do stream) são emitidos sem ``id:``, mas com ``cursor``
    composto no payload. O ``data:`` JSON inclui ``cursor`` no formato
    ``timestamp|dev_eui|event_type`` (e os campos do evento), além de
    ``app_id``.

    ``Last-Event-ID`` aceita preferencialmente um stream ID previamente
    recebido ou, por compatibilidade, o cursor legado composto
    ``time|dev_eui|event_type``. Um timestamp ISO puro é aceite como legado
    somente-timestamp com semântica **exclusiva**: apenas eventos com
    ``timestamp`` estritamente posterior ao valor são retomados; eventos no
    mesmo instante não são incluídos (use cursor composto/stream ID para
    retomar dentro do mesmo timestamp). Valor malformado responde ``400``.

    Na reconexão o servidor assina o stream antes do replay, captura um
    watermark imutável (último stream ID + cursor) e faz backfill ASC paginado
    do store até esse watermark, bufferizando o live. Eventos repetidos são
    deduplicados por stream ID/cursor; o stream tem precedência sobre o
    backfill. Se o último ID lido tiver sido podado do stream, ou se o
    backfill exceder o limite de páginas/timeout, emite-se um frame
    ``event: gap`` com ``data`` JSON
    ``{"reason":"trimmed"|"backfill_limit","last_id":...,"oldest_id":...,"cursor":...}``
    sem ``id:``; o cliente deve buscar a consulta histórica e retomar. O
    stream é um buffer curto; o store local do tenant é a fonte de verdade.
    """
    token = parse_resume_token(last_event_id)
    app_settings = _settings_for_request(request)
    fanout: Fanout = _require_state(request, "fanout")
    if token is not None and token.kind == "stream" and token.stream_id:
        await _reject_future_stream_id(fanout, app_id, token.stream_id)
    store: TelemetryStore | None = None
    if last_event_id:
        store = _require_state(request, "store")
    return StreamingResponse(
        event_stream(
            fanout,
            app_id,
            last_event_id=last_event_id,
            store=store,
            app_settings=app_settings,
        ),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )


@router.post("/apps/{app_id}/stream/tickets")
async def create_stream_ticket(
    app_id: str,
    request: Request,
    principal: Principal = Depends(require_read_access),
) -> JSONResponse:
    """Emite ticket efémero para o browser; a API key fica só no header."""
    app_settings = _settings_for_request(request)
    ticket, expires_in = issue_stream_ticket(
        app_settings.app_id,
        app_settings=app_settings,
    )
    return JSONResponse(
        {"ticket": ticket, "expires_in": expires_in},
        headers={"Cache-Control": "no-store"},
    )
