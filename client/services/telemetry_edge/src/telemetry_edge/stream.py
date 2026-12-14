"""Stream SSE e tickets efêmeros do telemetry_edge do tenant.

O stream é um consumidor direto do ``Fanout``: cada conexão assina apenas o
canal da sua app e repassa ``data:``/``event:``/``id:`` sem bufferização. Um
heartbeat ``: ping`` mantém a conexão viva quando não há eventos.

O ``id`` de cada evento é o cursor composto aceito pelo store local do tenant
(``time|dev_eui|event_type``). Na reconexão, ``Last-Event-ID`` dispara um
backfill curto no store antes de retomar o fan-out.

Todo o acesso é escopado ao ``settings.app_id`` do processo: a autenticação
recusa qualquer app divergente e o ticket só é emitido para o app do tenant.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from datetime import datetime
from typing import Any, AsyncIterator

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from fastapi.responses import JSONResponse, StreamingResponse

from telemetry_edge.auth import (
    Principal,
    issue_stream_ticket,
    require_read_access,
    require_stream_access,
)
from telemetry_edge.config import ConsumerSettings
from telemetry_edge.config import settings as default_settings
from telemetry_edge.fanout import Fanout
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


def _settings_for_request(request: Request) -> ConsumerSettings:
    configured = getattr(request.app.state, "settings", None)
    if isinstance(configured, ConsumerSettings):
        return configured
    return default_settings


def _cursor_of_item(item: TelemetryItem) -> str:
    return f"{item.timestamp.isoformat()}|{item.dev_eui}|{item.event_type}"


def _format_item(item: TelemetryItem, app_id: str) -> str:
    payload = {"app_id": app_id, **item.to_dict()}
    return (
        f"id: {_cursor_of_item(item)}\n"
        f"event: {item.event_type}\n"
        f"data: {json.dumps(payload, separators=(',', ':'), default=str)}"
        "\n\n"
    )


def parse_last_event_id(value: str) -> Cursor:
    """Converte ``Last-Event-ID`` no cursor composto do store."""
    parts = value.split("|")
    if len(parts) == 1:
        time_part, dev_eui, event_type = parts[0], None, None
    elif len(parts) == 3:
        time_part, dev_eui, event_type = parts
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid Last-Event-ID",
        )
    try:
        timestamp = parse_timestamp(time_part)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid Last-Event-ID",
        ) from exc
    return timestamp, dev_eui, event_type


def _row_cursor(row: dict[str, Any]) -> Cursor:
    timestamp = row["time"]
    if not isinstance(timestamp, datetime):
        timestamp = parse_timestamp(timestamp)
    return timestamp, str(row["dev_eui"]), str(row["event_type"])


def _is_after(cursor: Cursor, last: Cursor) -> bool:
    timestamp, dev_eui, event_type = cursor
    last_ts, last_dev, last_event = last
    if timestamp != last_ts:
        return timestamp > last_ts
    if last_dev is None:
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


async def replay_events(
    store: TelemetryStore,
    app_id: str,
    last_event_id: str,
    *,
    limit: int | None = None,
) -> list[TelemetryItem]:
    """Backfill curto: eventos estritamente posteriores ao cursor."""
    last = parse_last_event_id(last_event_id)
    max_rows = int(limit or default_settings.stream_resume_limit)
    rows = await store.query(
        app_id,
        from_=last[0],
        limit=max(1, max_rows),
    )
    selected = [row for row in rows if _is_after(_row_cursor(row), last)]
    selected.sort(key=_row_cursor)
    return [_row_to_item(row, app_id) for row in selected]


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


async def event_stream(
    fanout: Fanout,
    app_id: str,
    *,
    replayed: list[TelemetryItem] | None = None,
    heartbeat_seconds: float | None = None,
    app_settings: ConsumerSettings | None = None,
) -> AsyncIterator[str]:
    """Gera o corpo SSE até a desconexão do cliente."""
    for item in replayed or []:
        yield _format_item(item, app_id)

    heartbeat = heartbeat_seconds or _heartbeat_seconds(app_settings)
    subscription = fanout.subscribe(app_id)
    pending: asyncio.Future[TelemetryItem] = asyncio.ensure_future(
        anext(subscription)
    )
    try:
        while True:
            done, _ = await asyncio.wait({pending}, timeout=heartbeat)
            if not done:
                yield ": ping\n\n"
                continue
            try:
                item = pending.result()
            except StopAsyncIteration:
                break
            pending = asyncio.ensure_future(anext(subscription))
            yield _format_item(item, app_id)
    finally:
        if not pending.done():
            pending.cancel()
        with contextlib.suppress(BaseException):
            await pending
        with contextlib.suppress(BaseException):
            await subscription.aclose()  # type: ignore[attr-defined]


@router.get("/apps/{app_id}/stream")
async def stream(
    app_id: str,
    request: Request,
    principal: Principal = Depends(require_stream_access),
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
) -> StreamingResponse:
    """SSE ao vivo por app; aceita Bearer, ticket ou headers do edge."""
    app_settings = _settings_for_request(request)
    fanout: Fanout = _require_state(request, "fanout")
    replayed: list[TelemetryItem] = []
    if last_event_id:
        store: TelemetryStore = _require_state(request, "store")
        replayed = await replay_events(
            store,
            app_id,
            last_event_id,
            limit=app_settings.stream_resume_limit,
        )
    return StreamingResponse(
        event_stream(
            fanout,
            app_id,
            replayed=replayed,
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
    """Emite ticket efêmero para o browser; a API key fica só no header."""
    app_settings = _settings_for_request(request)
    ticket, expires_in = issue_stream_ticket(
        app_settings.app_id,
        app_settings=app_settings,
    )
    return JSONResponse(
        {"ticket": ticket, "expires_in": expires_in},
        headers={"Cache-Control": "no-store"},
    )
