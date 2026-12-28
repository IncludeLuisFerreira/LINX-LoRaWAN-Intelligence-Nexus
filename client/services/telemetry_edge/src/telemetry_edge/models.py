"""Modelo de telemetria compartilhado pelas camadas do telemetry_edge."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any


def parse_timestamp(value: Any) -> datetime:
    """Converte timestamp ISO-8601 (com ou sem ``Z``) em ``datetime`` aware.

    Levanta ``ValueError`` para valor ausente ou malformado: o envelope só é
    aceito quando a origem informa um instante de evento válido.
    """
    if isinstance(value, datetime):
        return (
            value
            if value.tzinfo is not None
            else value.replace(tzinfo=timezone.utc)
        )
    if not isinstance(value, str) or not value.strip():
        raise ValueError("timestamp ausente ou inválido")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, TypeError) as exc:
        raise ValueError(f"timestamp inválido: {value!r}") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


@dataclass(frozen=True)
class TelemetryItem:
    """Envelope de telemetria decodificado.

    ``app_id`` não faz parte do item: ele é sempre passado explicitamente
    pelas APIs de store e fan-out, derivado da routing key/exchange, para
    impedir que um payload forje o tenant.
    """

    dev_eui: str
    event_type: str
    payload: dict[str, Any]
    timestamp: datetime
    rssi: int | None = None
    snr: float | None = None
    envelope_id: str | None = None

    @property
    def cursor(self) -> str:
        """Cursor composto estável ``time|dev_eui|event_type``."""
        return f"{self.timestamp.isoformat()}|{self.dev_eui}|{self.event_type}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "dev_eui": self.dev_eui,
            "event_type": self.event_type,
            "payload": self.payload,
            "timestamp": self.timestamp.isoformat(),
            "rssi": self.rssi,
            "snr": self.snr,
            "envelope_id": self.envelope_id,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TelemetryItem":
        return cls(
            dev_eui=str(data["dev_eui"]),
            event_type=str(data["event_type"]),
            payload=dict(data.get("payload") or {}),
            timestamp=parse_timestamp(data.get("timestamp")),
            rssi=data.get("rssi"),
            snr=data.get("snr"),
            envelope_id=data.get("envelope_id"),
        )
