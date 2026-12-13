"""Helpers puros compartilhados pelos normalizadores (#376)."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from linx_shared.schemas.canonical_event import (
    CanonicalUplinkEvent,
    RadioInfo,
)


def parse_timestamp(value: Any) -> datetime:
    """Converte timestamp ISO (com ``Z``) em ``datetime`` UTC."""
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(
                value.strip().replace("Z", "+00:00")
            )
        except ValueError:
            return datetime.now(timezone.utc)
    else:
        return datetime.now(timezone.utc)

    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def make_radio(
    rssi: Any = None, snr: Any = None, gateway_id: Any = None
) -> RadioInfo | None:
    """Monta ``RadioInfo`` convertendo tipos, ou ``None`` se vazio."""
    if rssi is None and snr is None and gateway_id is None:
        return None

    parsed_rssi: int | None = None
    if rssi is not None:
        try:
            parsed_rssi = int(rssi)
        except (TypeError, ValueError):
            parsed_rssi = None

    parsed_snr: float | None = None
    if snr is not None:
        try:
            parsed_snr = float(snr)
        except (TypeError, ValueError):
            parsed_snr = None

    parsed_gateway = str(gateway_id) if gateway_id is not None else None
    return RadioInfo(
        rssi=parsed_rssi,
        snr=parsed_snr,
        gateway_id=parsed_gateway,
    )


def build_event(
    *,
    event: str,
    provider: str,
    app_id: uuid.UUID,
    dev_eui: str,
    timestamp: datetime,
    payload_raw: str,
    decoded: dict[str, Any] | None,
    radio: RadioInfo | None,
    network_connection_id: uuid.UUID,
) -> CanonicalUplinkEvent:
    return CanonicalUplinkEvent(
        event=event,  # type: ignore[arg-type]
        event_id=uuid.uuid4(),
        provider=provider,
        app_id=app_id,
        dev_eui=str(dev_eui).lower(),
        timestamp=timestamp,
        payload_raw=payload_raw,
        decoded=decoded,
        radio=radio,
        network_connection_id=network_connection_id,
    )


def require_dev_eui(raw: dict[str, Any], provider: str) -> str:
    dev_eui = raw.get("dev_eui") or raw.get("devEui")
    if not dev_eui:
        raise ValueError(f"{provider} payload missing dev_eui")
    return str(dev_eui)
