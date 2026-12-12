"""Consulta histórica de telemetria (#367, slice I3).

Servida pelo store central (TimescaleDB) — é backfill/replay, não polling de
tempo real. Toda consulta é filtrada pelo ``app_id`` da rota, que já foi
autenticado; o cursor ``before`` usa o formato composto compatível com o
``telemetry_consumer`` (``time|dev_eui|event_type``).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from telemetry_edge.auth import Principal, require_read_access
from telemetry_edge.models import parse_timestamp
from telemetry_edge.store import TelemetryStore

router = APIRouter(tags=["Telemetry"])

MAX_LIMIT = 100


def _require_store(request: Request) -> TelemetryStore:
    store = getattr(request.app.state, "store", None)
    if store is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Telemetry store unavailable",
        )
    return store


def _serialize(row: dict[str, Any]) -> dict[str, Any]:
    timestamp = row["time"]
    if not isinstance(timestamp, datetime):
        timestamp = parse_timestamp(timestamp)
    return {
        "app_id": str(row["app_id"]),
        "dev_eui": str(row["dev_eui"]),
        "event_type": str(row["event_type"]),
        "timestamp": timestamp.isoformat(),
        "payload": row.get("payload") or {},
        "rssi": row.get("rssi"),
        "snr": row.get("snr"),
    }


def _cursor(row: dict[str, Any]) -> str:
    timestamp = row["time"]
    if not isinstance(timestamp, datetime):
        timestamp = parse_timestamp(timestamp)
    return f"{timestamp.isoformat()}|{row['dev_eui']}|{row['event_type']}"


def _clamp_limit(limit: int) -> int:
    return max(1, min(int(limit), MAX_LIMIT))


def _validate_timestamp(value: str | None, name: str) -> str | None:
    if value is None:
        return None
    try:
        parse_timestamp(value)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid {name}",
        ) from exc
    return value


async def _query(
    request: Request,
    app_id: str,
    *,
    dev_eui: str | None,
    from_: str | None,
    to: str | None,
    limit: int,
    before: str | None,
) -> dict[str, Any]:
    store = _require_store(request)
    from_ = _validate_timestamp(from_, "from")
    to = _validate_timestamp(to, "to")
    page_limit = _clamp_limit(limit)
    _validate_timestamp(
        before.split("|", 1)[0] if before else None, "before"
    )
    try:
        rows = await store.query(
            app_id,
            dev_eui=dev_eui,
            from_=from_,
            to=to,
            limit=page_limit,
            before=before,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid cursor",
        ) from exc

    items = [_serialize(row) for row in rows]
    return {
        "items": items,
        "next_before": _cursor(rows[-1]) if rows else None,
        "has_more": len(rows) == page_limit,
    }


@router.get("/apps/{app_id}/devices/{dev_eui}/telemetry")
async def device_history(
    app_id: str,
    dev_eui: str,
    request: Request,
    principal: Principal = Depends(require_read_access),
    from_: str | None = Query(default=None, alias="from"),
    to: str | None = Query(default=None),
    limit: int = Query(default=MAX_LIMIT),
    before: str | None = Query(default=None),
) -> dict[str, Any]:
    """Histórico de um device, paginado por cursor ``before``."""
    return await _query(
        request,
        app_id,
        dev_eui=dev_eui,
        from_=from_,
        to=to,
        limit=limit,
        before=before,
    )


@router.get("/apps/{app_id}/telemetry")
async def app_history(
    app_id: str,
    request: Request,
    principal: Principal = Depends(require_read_access),
    from_: str | None = Query(default=None, alias="from"),
    to: str | None = Query(default=None),
    limit: int = Query(default=MAX_LIMIT),
    before: str | None = Query(default=None),
) -> dict[str, Any]:
    """Histórico de todos os devices da app."""
    return await _query(
        request,
        app_id,
        dev_eui=None,
        from_=from_,
        to=to,
        limit=limit,
        before=before,
    )
