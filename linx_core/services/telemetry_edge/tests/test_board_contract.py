"""Transformação do envelope coletado para o contrato de saída (#TBD)."""

from datetime import datetime, timezone

from telemetry_edge.boards.contract import build_outbound
from telemetry_edge.models import TelemetryItem


def _item(payload, **kw):
    return TelemetryItem(
        dev_eui="aabbcc",
        event_type="up",
        payload=payload,
        timestamp=datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc),
        rssi=-98,
        snr=7.5,
        envelope_id="e-1",
        **kw,
    )


def test_keeps_only_numerics_and_adds_radio():
    out = build_outbound(
        _item({"temperature": 21.5, "humidity": 60, "label": "x", "ok": True})
    )
    assert out is not None
    assert out.values == {
        "temperature": 21.5,
        "humidity": 60,
        "rssi": -98,
        "snr": 7.5,
    }
    assert out.timestamp_ms == 1797163200000
    assert out.device_name == "aabbcc"
    assert out.app_id == ""


def test_returns_none_without_numeric_values():
    out = build_outbound(
        _item({"payload_raw": "AA==", "provider": "chirpstack"})
    )
    assert out is None


def test_device_name_override():
    out = build_outbound(_item({"v": 1}), device_name="sensor-1")
    assert out.device_name == "sensor-1"


def test_send_radio_false_omits_rssi_snr():
    out = build_outbound(_item({"v": 1}), send_radio=False)
    assert out.values == {"v": 1}
