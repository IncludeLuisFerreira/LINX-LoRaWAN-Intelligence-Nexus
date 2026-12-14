"""Testes dos normalizadores por provedor (#376)."""

import uuid

import pytest
from linx_shared.schemas.canonical_event import CanonicalUplinkEvent

from control_api.ingest.errors import NormalizationError
from control_api.ingest.normalizer import normalize

APP_ID = uuid.uuid4()
CONNECTION_ID = uuid.uuid4()
DEV_EUI = "0102030405060708"


def _normalize(provider: str, raw) -> CanonicalUplinkEvent:
    return normalize(provider, raw, APP_ID, CONNECTION_ID)


def test_normalize_chirpstack():
    event = _normalize(
        "chirpstack",
        {
            "deviceInfo": {
                "devEui": DEV_EUI,
                "applicationId": str(APP_ID),
            },
            "time": "2026-12-11T12:34:56.789Z",
            "data": "AQIDBA==",
            "object": {"temperature": 21.5},
            "rxInfo": [
                {
                    "gatewayId": "gw-01",
                    "rssi": -95,
                    "snr": 7.5,
                }
            ],
        },
    )

    assert event.provider == "chirpstack"
    assert event.dev_eui == DEV_EUI
    assert event.payload_raw == "AQIDBA=="
    assert event.decoded == {"temperature": 21.5}
    assert event.radio.rssi == -95
    assert event.radio.snr == 7.5
    assert event.radio.gateway_id == "gw-01"
    assert event.app_id == APP_ID
    assert event.network_connection_id == CONNECTION_ID
    assert event.timestamp.tzinfo is not None


def test_normalize_chirpstack_join():
    event = _normalize(
        "chirpstack",
        {
            "deviceInfo": {"devEui": DEV_EUI},
            "joinServerContext": {"devAddr": "..."},
        },
    )

    assert event.event == "join"


def test_normalize_ttn():
    event = _normalize(
        "ttn",
        {
            "end_device_ids": {
                "device_id": "sensor-1",
                "dev_eui": DEV_EUI,
                "application_ids": {"application_id": "my-ttn-app"},
            },
            "received_at": "2026-12-11T12:34:56.789Z",
            "uplink_message": {
                "frm_payload": "AQIDBA==",
                "decoded_payload": {"temperature": 21.5},
                "rx_metadata": [
                    {
                        "gateway_ids": {"gateway_id": "gw-01"},
                        "rssi": -95,
                        "snr": 7.5,
                    }
                ],
            },
        },
    )

    assert event.provider == "ttn"
    assert event.dev_eui == DEV_EUI
    assert event.payload_raw == "AQIDBA=="
    assert event.decoded == {"temperature": 21.5}
    assert event.radio.gateway_id == "gw-01"


def test_normalize_ttn_join_accept():
    event = _normalize(
        "ttn",
        {
            "end_device_ids": {"dev_eui": DEV_EUI},
            "join_accept": {"session_key_id": "..."},
            "received_at": "2026-12-11T12:34:56.789Z",
        },
    )

    assert event.event == "join"


def test_normalize_ttn_ignores_non_list_rx_metadata():
    event = _normalize(
        "ttn",
        {
            "end_device_ids": {"dev_eui": DEV_EUI},
            "uplink_message": {"rx_metadata": "invalid"},
        },
    )

    assert event.radio is None


def test_normalize_everynet():
    event = _normalize(
        "everynet",
        {
            "meta": {
                "device": DEV_EUI,
                "time": "2026-12-11T12:34:56.789Z",
                "gateway": "gw-01",
            },
            "params": {
                "payload": "AQIDBA==",
                "decoded": {"temperature": 21.5},
                "rssi": -95,
                "snr": 7.5,
            },
        },
    )

    assert event.provider == "everynet"
    assert event.dev_eui == DEV_EUI
    assert event.payload_raw == "AQIDBA=="
    assert event.decoded == {"temperature": 21.5}
    assert event.radio.gateway_id == "gw-01"


def test_normalize_generic():
    event = _normalize(
        "generic_ingest",
        {
            "event": "uplink",
            "dev_eui": DEV_EUI,
            "timestamp": "2026-12-11T12:34:56.789Z",
            "payload_raw": "AQIDBA==",
            "decoded": {"temperature": 21.5},
            "radio": {"rssi": -95, "snr": 7.5, "gateway_id": "gw-01"},
        },
    )

    assert event.provider == "generic_ingest"
    assert event.dev_eui == DEV_EUI
    assert event.radio.gateway_id == "gw-01"


def test_generic_rejects_unknown_event():
    with pytest.raises(NormalizationError):
        _normalize(
            "generic_ingest",
            {"dev_eui": DEV_EUI, "event": "bogus"},
        )


@pytest.mark.parametrize(
    ("provider", "raw"),
    [
        ("chirpstack", {"deviceInfo": {}}),
        ("ttn", {"uplink_message": {}}),
        ("everynet", {"meta": {}, "params": {}}),
        ("generic_ingest", {}),
    ],
)
def test_missing_dev_eui_rejected(provider, raw):
    with pytest.raises(NormalizationError, match="dev_eui"):
        _normalize(provider, raw)


@pytest.mark.parametrize(
    ("provider", "raw"),
    [
        (
            "chirpstack",
            {"deviceInfo": {"devEui": DEV_EUI}, "rxInfo": "not-a-list"},
        ),
        (
            "ttn",
            {
                "end_device_ids": {"dev_eui": DEV_EUI},
                "uplink_message": ["not", "an", "object"],
            },
        ),
        (
            "everynet",
            {"meta": {"device": DEV_EUI}, "params": ["not", "an", "object"]},
        ),
        ("generic_ingest", {"dev_eui": DEV_EUI, "decoded": "invalid"}),
    ],
)
def test_malformed_payload_rejected_without_crashing(provider, raw):
    with pytest.raises(NormalizationError):
        _normalize(provider, raw)


def test_unknown_provider_rejected():
    with pytest.raises(NormalizationError, match="unsupported"):
        _normalize("bogus", {"dev_eui": DEV_EUI})


def test_non_object_payload_rejected():
    with pytest.raises(NormalizationError, match="object"):
        _normalize("generic_ingest", ["not", "an", "object"])
