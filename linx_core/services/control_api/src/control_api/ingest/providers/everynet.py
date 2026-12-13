"""Normalizador de uplinks do Everynet (#376)."""

from __future__ import annotations

import uuid
from typing import Any

from linx_shared.schemas.canonical_event import CanonicalUplinkEvent

from control_api.ingest.common import build_event, make_radio, parse_timestamp
from control_api.ingest.errors import NormalizationError

PROVIDER = "everynet"


def _dev_eui(raw: dict[str, Any]) -> str:
    meta = raw.get("meta") or {}
    dev_eui = (
        raw.get("dev_eui")
        or raw.get("devEui")
        or meta.get("device")
        or meta.get("dev_eui")
    )
    if not dev_eui:
        raise NormalizationError("everynet payload missing dev_eui")
    return str(dev_eui)


def normalize(
    raw: dict[str, Any],
    app_id: uuid.UUID,
    network_connection_id: uuid.UUID,
) -> CanonicalUplinkEvent:
    dev_eui = _dev_eui(raw)
    meta = raw.get("meta") or {}
    params = raw.get("params") or {}
    radio = make_radio(
        params.get("rssi"),
        params.get("snr"),
        meta.get("gateway") or params.get("gateway_id"),
    )
    event = raw.get("event") or "uplink"
    return build_event(
        event=event,
        provider=PROVIDER,
        app_id=app_id,
        dev_eui=dev_eui,
        timestamp=parse_timestamp(meta.get("time") or raw.get("timestamp")),
        payload_raw=str(
            params.get("payload") or raw.get("payload_raw") or ""
        ),
        decoded=params.get("decoded") or raw.get("decoded"),
        radio=radio,
        network_connection_id=network_connection_id,
    )
