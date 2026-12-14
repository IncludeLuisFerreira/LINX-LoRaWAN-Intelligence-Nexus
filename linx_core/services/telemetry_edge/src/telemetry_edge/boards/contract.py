"""Contrato canônico de saída de telemetria para boards IoT."""

from __future__ import annotations

from dataclasses import dataclass

from telemetry_edge.models import TelemetryItem


@dataclass(frozen=True)
class OutboundTelemetry:
    """Evento pronto para qualquer board, independente do provedor."""

    app_id: str
    device_name: str
    event_type: str
    timestamp_ms: int
    values: dict[str, float | int]
    rssi: int | None = None
    snr: float | None = None
    envelope_id: str | None = None


def build_outbound(
    item: TelemetryItem,
    *,
    device_name: str | None = None,
    send_radio: bool = True,
) -> OutboundTelemetry | None:
    """Converte o item coletado no contrato de saída.

    Somente valores numéricos viram telemetria do board: strings do payload
    (``payload_raw``, ``provider``, ...) não são medidas. Sem nenhum valor
    numérico o evento é descartado, mesmo com rssi/snr disponíveis.
    """
    values: dict[str, float | int] = {}
    for key, value in item.payload.items():
        if isinstance(value, bool):
            continue
        if isinstance(value, (int, float)):
            values[str(key)] = value

    if not values:
        return None

    if send_radio:
        if item.rssi is not None:
            values["rssi"] = item.rssi
        if item.snr is not None:
            values["snr"] = item.snr

    return OutboundTelemetry(
        app_id="",
        device_name=device_name or item.dev_eui,
        event_type=item.event_type,
        timestamp_ms=int(item.timestamp.timestamp() * 1000),
        values=values,
        rssi=item.rssi,
        snr=item.snr,
        envelope_id=item.envelope_id,
    )
