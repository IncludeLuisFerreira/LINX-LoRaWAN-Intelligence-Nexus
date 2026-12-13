"""Envelope canônico de uplink, independente do provedor southbound (#376)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from linx_shared.core.uuid4 import UUID4

EventType = Literal["uplink", "join", "status"]


class RadioInfo(BaseModel):
    """Metadados de rádio extraídos do payload do provedor."""

    rssi: int | None = None
    snr: float | None = None
    gateway_id: str | None = None


class CanonicalUplinkEvent(BaseModel):
    """Único formato publicado em ``tenant.{app_id}.canonical``.

    Campos de payload bruto do provedor **não** existem aqui de propósito: a
    fila só recebe o evento normalizado.
    """

    model_config = ConfigDict(extra="forbid")

    event: EventType
    event_id: UUID4
    provider: str
    app_id: UUID4
    dev_eui: str
    timestamp: datetime
    payload_raw: str
    decoded: dict[str, Any] | None = None
    radio: RadioInfo | None = None
    network_connection_id: UUID4
