"""Testes dos schemas do evento canônico e de conexão (#376)."""

import uuid
from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from linx_shared.schemas.canonical_event import (
    CanonicalUplinkEvent,
    RadioInfo,
)
from linx_shared.schemas.network_connection import (
    NetworkConnectionResponse,
    mask_config,
)


def _event(**overrides):
    data = {
        "event": "uplink",
        "event_id": uuid.uuid4(),
        "provider": "ttn",
        "app_id": uuid.uuid4(),
        "dev_eui": "0102030405060708",
        "timestamp": datetime.now(timezone.utc),
        "payload_raw": "AQIDBA==",
        "decoded": {"temperature": 21.5},
        "radio": {"rssi": -95, "snr": 7.5, "gateway_id": "gw-01"},
        "network_connection_id": uuid.uuid4(),
    }
    data.update(overrides)
    return data


def test_event_valid_full() -> None:
    event = CanonicalUplinkEvent(**_event())

    assert event.event == "uplink"
    assert isinstance(event.radio, RadioInfo)
    assert event.radio.rssi == -95
    assert event.decoded == {"temperature": 21.5}


@pytest.mark.parametrize("event_type", ["uplink", "join", "status"])
def test_event_accepts_enum(event_type) -> None:
    assert CanonicalUplinkEvent(**_event(event=event_type)).event == event_type


def test_event_rejects_unknown_event() -> None:
    with pytest.raises(ValidationError):
        CanonicalUplinkEvent(**_event(event="bogus"))


def test_event_optional_fields_default() -> None:
    data = _event()
    data.pop("decoded")
    data.pop("radio")

    event = CanonicalUplinkEvent(**data)

    assert event.decoded is None
    assert event.radio is None


def test_network_connection_response_masks_config() -> None:
    config = {
        "base_url": "https://eu1.cloud.thethings.network",
        "api_key": "NNSXS.secret",
        "application_id": "my-app",
        "webhook_token": "secret-token",
    }

    masked = mask_config(config)

    assert masked["base_url"] == config["base_url"]
    assert masked["application_id"] == "my-app"
    assert masked["api_key"] == "***"
    assert masked["webhook_token"] == "***"


def test_network_connection_response_build() -> None:
    connection = type(
        "Connection",
        (),
        {
            "id": uuid.uuid4(),
            "tenant_id": uuid.uuid4(),
            "app_id": uuid.uuid4(),
            "name": "TTN Europa",
            "provider_type": "ttn",
            "status": "active",
            "is_default": True,
            "created_at": datetime.now(timezone.utc),
        },
    )()

    response = NetworkConnectionResponse.from_connection(
        connection,
        config={"base_url": "https://ttn", "api_key": "secret"},
        ingest_token="linx_ingest_abc",
    )

    assert response.id == connection.id
    assert response.ingest_token == "linx_ingest_abc"
    assert response.config["api_key"] == "***"
    assert response.config["base_url"] == "https://ttn"
