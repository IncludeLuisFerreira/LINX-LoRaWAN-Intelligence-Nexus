"""Normalizador de uplinks do TTN (The Things Stack v3) (#376)."""

from __future__ import annotations

import uuid
from typing import Any

from linx_shared.schemas.canonical_event import CanonicalUplinkEvent

from control_api.ingest.common import build_event, make_radio, parse_timestamp
from control_api.ingest.errors import NormalizationError

PROVIDER = "ttn"


def _dev_eui(raw: dict[str, Any]) -> str:
    ids = raw.get("end_device_ids") or {}
    dev_eui = ids.get("dev_eui") or raw.get("dev_eui") or ids.get("device_id")
    if not dev_eui:
        raise NormalizationError("ttn payload missing dev_eui")
    return str(dev_eui)


def normalize(
    raw: dict[str, Any],
    app_id: uuid.UUID,
    network_connection_id: uuid.UUID,
) -> CanonicalUplinkEvent:
    dev_eui = _dev_eui(raw)
    uplink = raw.get("uplink_message") or {}
    rx_metadata = uplink.get("rx_metadata")
    if not isinstance(rx_metadata, list):
        rx_metadata = []
    first_rx = rx_metadata[0] if rx_metadata else {}
    gateway_ids = first_rx.get("gateway_ids") or {}
    radio = make_radio(
        first_rx.get("rssi"),
        first_rx.get("snr"),
        gateway_ids.get("gateway_id") or first_rx.get("gateway_id"),
    )
    event = (
        "join"
        if raw.get("event") == "join" or "join_accept" in raw
        else "uplink"
    )
    return build_event(
        event=event,
        provider=PROVIDER,
        app_id=app_id,
        dev_eui=dev_eui,
        timestamp=parse_timestamp(
            raw.get("received_at") or uplink.get("received_at")
        ),
        payload_raw=str(
            uplink.get("frm_payload") or raw.get("payload_raw") or ""
        ),
        decoded=uplink.get("decoded_payload") or raw.get("decoded"),
        radio=radio,
        network_connection_id=network_connection_id,
    )
