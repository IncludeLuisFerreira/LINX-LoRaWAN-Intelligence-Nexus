"""Normalizador do provedor de ingestão genérica (#376)."""

from __future__ import annotations

import uuid
from typing import Any

from linx_shared.schemas.canonical_event import (
    CanonicalUplinkEvent,
    RadioInfo,
)

from control_api.ingest.common import build_event, make_radio, parse_timestamp
from control_api.ingest.errors import NormalizationError

PROVIDER = "generic_ingest"


def _dev_eui(raw: dict[str, Any]) -> str:
    dev_eui = raw.get("dev_eui") or raw.get("devEui")
    if not dev_eui:
        raise NormalizationError("generic_ingest payload missing dev_eui")
    return str(dev_eui)


def _radio(raw: dict[str, Any]) -> RadioInfo | None:
    radio = raw.get("radio")
    if isinstance(radio, dict):
        return make_radio(
            radio.get("rssi"),
            radio.get("snr"),
            radio.get("gateway_id") or radio.get("gatewayId"),
        )
    return make_radio(raw.get("rssi"), raw.get("snr"), raw.get("gateway_id"))


def normalize(
    raw: dict[str, Any],
    app_id: uuid.UUID,
    network_connection_id: uuid.UUID,
) -> CanonicalUplinkEvent:
    dev_eui = _dev_eui(raw)
    return build_event(
        event=raw.get("event") or "uplink",
        provider=PROVIDER,
        app_id=app_id,
        dev_eui=dev_eui,
        timestamp=parse_timestamp(raw.get("timestamp")),
        payload_raw=str(raw.get("payload_raw") or raw.get("data") or ""),
        decoded=raw.get("decoded"),
        radio=_radio(raw),
        network_connection_id=network_connection_id,
    )
