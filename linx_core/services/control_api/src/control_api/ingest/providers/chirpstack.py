"""Normalizador de uplinks do ChirpStack v4 (#376)."""

from __future__ import annotations

import uuid
from typing import Any

from linx_shared.schemas.canonical_event import CanonicalUplinkEvent

from control_api.ingest.common import build_event, make_radio, parse_timestamp
from control_api.ingest.errors import NormalizationError

PROVIDER = "chirpstack"


def _dev_eui(raw: dict[str, Any]) -> str:
    device_info = raw.get("deviceInfo") or {}
    dev_eui = (
        device_info.get("devEui") or raw.get("devEui") or raw.get("dev_eui")
    )
    if not dev_eui:
        raise NormalizationError("chirpstack payload missing dev_eui")
    return str(dev_eui)


def normalize(
    raw: dict[str, Any],
    app_id: uuid.UUID,
    network_connection_id: uuid.UUID,
) -> CanonicalUplinkEvent:
    dev_eui = _dev_eui(raw)
    rx_info = raw.get("rxInfo") or []
    first_rx = rx_info[0] if rx_info else {}
    radio = make_radio(
        first_rx.get("rssi"),
        first_rx.get("snr"),
        first_rx.get("gatewayId") or first_rx.get("gateway_id"),
    )
    is_join = bool(raw.get("joinServerContext")) or (
        raw.get("event") == "join"
    )
    return build_event(
        event="join" if is_join else "uplink",
        provider=PROVIDER,
        app_id=app_id,
        dev_eui=dev_eui,
        timestamp=parse_timestamp(raw.get("time")),
        payload_raw=str(raw.get("data") or ""),
        decoded=raw.get("object"),
        radio=radio,
        network_connection_id=network_connection_id,
    )
