"""Testes do consumidor central (G1), sem broker real."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from telemetry_edge import consumer
from telemetry_edge.config import Settings


class FakeExchange:
    instances: list["FakeExchange"] = []

    def __init__(self, channel, name, exchange_type="topic", durable=False):
        self.channel = channel
        self.name = name
        self.exchange_type = exchange_type
        self.durable = durable
        self.declared = False
        FakeExchange.instances.append(self)

    def declare(self):
        self.declared = True


class FakeQueue:
    def __init__(self, channel, name, durable=False, auto_delete=False):
        self.channel = channel
        self.name = name
        self.durable = durable
        self.auto_delete = auto_delete
        self.declared = False
        self.bindings: list[tuple[str, str]] = []

    def declare(self):
        self.declared = True

    def bind(self, exchange, routing_key):
        self.bindings.append((exchange.name, routing_key))


class FakeAmqp:
    Queue = FakeQueue
    Exchange = FakeExchange
    Connection = staticmethod(lambda url: None)


@pytest.fixture(autouse=True)
def _reset_fake_exchanges():
    FakeExchange.instances = []
    yield
    FakeExchange.instances = []


def _settings(**overrides):
    values = {
        "rabbit_url": "amqp://telemetry:telemetry@localhost:5672/",
        "store_url": (
            "postgresql://tenant:tenantpass@localhost:55442/telemetry"
        ),
    }
    values.update(overrides)
    return Settings(**values)


def test_decodes_routing_key():
    body = json.dumps(
        {
            "app_id": "app-1",
            "dev_eui": "aabbcc",
            "event_type": "up",
            "payload": {"temperature": 21.5},
            "timestamp": "2026-12-12T10:00:00Z",
            "rssi": -42,
            "snr": 9.5,
        }
    ).encode()

    app_id, item = consumer.decode_envelope(
        "application.app-1.device.aabbcc.up", body
    )

    assert app_id == "app-1"
    assert item.dev_eui == "aabbcc"
    assert item.event_type == "up"
    assert item.payload == {"temperature": 21.5}
    assert item.rssi == -42
    assert item.snr == 9.5
    assert item.timestamp == datetime(2026, 12, 12, 10, tzinfo=timezone.utc)


def test_parse_routing_key_rejects_malformed():
    with pytest.raises(ValueError):
        consumer.parse_routing_key("application.app-1.device.aabbcc")
    with pytest.raises(ValueError):
        consumer.parse_routing_key("tenant.app-1.device.aabbcc.up")


def test_decode_rejects_app_id_mismatch():
    body = json.dumps(
        {
            "app_id": "app-2",
            "payload": {},
            "timestamp": "2026-12-12T10:00:00Z",
        }
    ).encode()
    with pytest.raises(ValueError):
        consumer.decode_envelope("application.app-1.device.aabbcc.up", body)


def test_decode_rejects_invalid_json():
    with pytest.raises(ValueError):
        consumer.decode_envelope(
            "application.app-1.device.aabbcc.up", b"not-json"
        )


def test_binds_central_queue():
    settings = _settings(
        central_exchanges=("linx.telemetry.app-1,linx.telemetry.app-2")
    )
    telemetry_consumer = consumer.TelemetryConsumer(
        settings, handler=None, amqp=FakeAmqp
    )

    queue = telemetry_consumer.declare_topology(channel=object())

    assert queue.name == "linx.telemetry.central"
    assert queue.durable is True
    assert queue.auto_delete is False
    assert queue.declared is True
    assert sorted(exchange.name for exchange in FakeExchange.instances) == [
        "linx.events",
        "linx.telemetry.app-1",
        "linx.telemetry.app-2",
    ]
    assert queue.bindings == [
        ("linx.telemetry.app-1", "#"),
        ("linx.telemetry.app-2", "#"),
        ("linx.events", "tenant.*.canonical"),
    ]


def test_binds_canonical_exchange_without_central_exchanges():
    telemetry_consumer = consumer.TelemetryConsumer(
        _settings(), handler=None, amqp=FakeAmqp
    )

    queue = telemetry_consumer.declare_topology(channel=object())

    assert queue.bindings == [("linx.events", "tenant.*.canonical")]


CANONICAL_APP_ID = "0b9d1f2e-3c4d-4e5f-8a9b-0c1d2e3f4a5b"
CANONICAL_ROUTING_KEY = f"tenant.{CANONICAL_APP_ID}.canonical"

CANONICAL_BODY = {
    "event": "uplink",
    "event_id": "8f14e45f-ceea-467a-9575-4b0c2a8d1f11",
    "provider": "ttn",
    "app_id": CANONICAL_APP_ID,
    "dev_eui": "aabbcc",
    "timestamp": "2026-12-12T10:00:00Z",
    "payload_raw": "AQID",
    "decoded": {"temperature": 21.5},
    "radio": {"rssi": -42, "snr": 9.5},
    "network_connection_id": "0b9d1f2e-3c4d-4e5f-8a9b-0c1d2e3f4a5b",
}


def test_decodes_canonical_envelope():
    body = json.dumps(CANONICAL_BODY).encode()

    app_id, item = consumer.decode_envelope(CANONICAL_ROUTING_KEY, body)

    assert app_id == CANONICAL_APP_ID
    assert item.dev_eui == "aabbcc"
    assert item.event_type == "up"
    assert item.payload == {
        "temperature": 21.5,
        "payload_raw": "AQID",
        "provider": "ttn",
        "network_connection_id": "0b9d1f2e-3c4d-4e5f-8a9b-0c1d2e3f4a5b",
    }
    assert item.rssi == -42
    assert item.snr == 9.5
    assert item.envelope_id == "8f14e45f-ceea-467a-9575-4b0c2a8d1f11"
    assert item.timestamp == datetime(2026, 12, 12, 10, tzinfo=timezone.utc)


def test_canonical_without_decoded_and_radio():
    body = dict(CANONICAL_BODY)
    body.pop("decoded")
    body.pop("radio")

    _, item = consumer.decode_envelope(
        CANONICAL_ROUTING_KEY, json.dumps(body).encode()
    )

    assert item.payload == {
        "payload_raw": "AQID",
        "provider": "ttn",
        "network_connection_id": "0b9d1f2e-3c4d-4e5f-8a9b-0c1d2e3f4a5b",
    }
    assert item.rssi is None
    assert item.snr is None


@pytest.mark.parametrize(
    "mutate",
    [
        lambda body: body.update(
            app_id="11111111-1111-1111-1111-111111111111"
        ),
        lambda body: body.update(event="telemetry"),
        lambda body: body.pop("timestamp"),
        lambda body: body.update(decoded=["x"]),
        lambda body: body.update(dev_eui=""),
        lambda body: body.update(payload_raw=42),
        lambda body: body.update(radio="strong"),
        lambda body: body.update(radio={"rssi": "forte"}),
        lambda body: body.update(radio={"rssi": True}),
    ],
)
def test_canonical_rejects_invalid(mutate):
    body = dict(CANONICAL_BODY)
    mutate(body)

    with pytest.raises(ValueError):
        consumer.decode_envelope(
            CANONICAL_ROUTING_KEY, json.dumps(body).encode()
        )


def test_canonical_rejects_non_uuid_app_id():
    with pytest.raises(ValueError):
        consumer.decode_envelope(
            "tenant.app-1.canonical", json.dumps(CANONICAL_BODY).encode()
        )


def test_canonical_uplink_matches_legacy_event_type():
    legacy = json.dumps(
        {
            "dev_eui": "aabbcc",
            "event_type": "up",
            "payload": {"temperature": 21.5},
            "timestamp": "2026-12-12T10:00:00Z",
        }
    ).encode()
    _, legacy_item = consumer.decode_envelope(
        f"application.{CANONICAL_APP_ID}.device.aabbcc.up", legacy
    )
    _, canonical_item = consumer.decode_envelope(
        CANONICAL_ROUTING_KEY, json.dumps(CANONICAL_BODY).encode()
    )

    assert legacy_item.event_type == canonical_item.event_type == "up"
