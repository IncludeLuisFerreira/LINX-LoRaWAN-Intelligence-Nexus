"""Testes do consumidor do tenant, sem broker real."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest
from fastapi import FastAPI

from telemetry_edge import consumer, main
from telemetry_edge.config import ConsumerSettings
from telemetry_edge.models import TelemetryItem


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
        "app_id": "app-a",
        "rabbit_url": "amqp://tenant:ci-rabbit-pass@localhost:5672/%2f",
    }
    values.update(overrides)
    return ConsumerSettings(**values)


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


def test_binds_edge_queue_to_tenant_exchange():
    settings = _settings(app_id="app-1")
    telemetry_consumer = consumer.TelemetryConsumer(
        settings, handler=None, amqp=FakeAmqp
    )

    queue = telemetry_consumer.declare_topology(channel=object())

    assert settings.edge_queue_name == "linx.telemetry.app-1.edge"
    assert queue.name == "linx.telemetry.app-1.edge"
    assert queue.durable is True
    assert queue.auto_delete is False
    assert queue.declared is True
    assert [exchange.name for exchange in FakeExchange.instances] == [
        "linx.telemetry.app-1",
        "linx.telemetry.app-1.events",
    ]
    assert FakeExchange.instances[0].exchange_type == "topic"
    assert FakeExchange.instances[0].durable is True
    assert FakeExchange.instances[1].exchange_type == "topic"
    assert FakeExchange.instances[1].durable is True
    assert queue.bindings == [
        ("linx.telemetry.app-1", "application.app-1.#"),
        ("linx.telemetry.app-1.events", "tenant.app-1.canonical"),
    ]


def test_decodes_canonical_event_contract():
    canonical_app = "3a4b5c6d-1e2f-4a5b-8c7d-9e0f1a2b3c4d"
    body = json.dumps(
        {
            "event": "uplink",
            "event_id": "8f14e45f-ceea-467a-8a36-dedd4bea2543",
            "provider": "ttn",
            "app_id": canonical_app,
            "dev_eui": "aabbcc",
            "timestamp": "2026-12-12T10:00:00Z",
            "payload_raw": "AQIDBA==",
            "decoded": {"temperature": 21.5},
            "radio": {"rssi": -90, "snr": 7.5},
            "network_connection_id": ("11111111-1111-4111-8111-111111111111"),
        }
    ).encode()

    app_id, item = consumer.decode_envelope(
        f"tenant.{canonical_app}.canonical", body
    )

    assert app_id == canonical_app
    assert item.dev_eui == "aabbcc"
    assert item.event_type == "up"
    assert item.rssi == -90
    assert item.snr == 7.5
    assert item.envelope_id == "8f14e45f-ceea-467a-8a36-dedd4bea2543"
    assert item.payload == {
        "temperature": 21.5,
        "payload_raw": "AQIDBA==",
        "provider": "ttn",
        "network_connection_id": "11111111-1111-4111-8111-111111111111",
    }


async def test_lifespan_handler_only_fans_out_without_store_write(
    monkeypatch,
):
    item = TelemetryItem(
        dev_eui="aabbcc",
        event_type="up",
        payload={"temperature": 21.0},
        timestamp=datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc),
        rssi=-41,
        snr=9.0,
    )

    class FakeStore:
        def __init__(self, *args, **kwargs):
            self.write_calls: list[tuple] = []
            self.connected = False
            self.closed = False
            FakeStore.instance = self

        async def connect(self):
            self.connected = True

        async def close(self):
            self.closed = True

        async def write(self, app_id, event):
            self.write_calls.append((app_id, event))

    class FakeFanout:
        def __init__(self, redis_url, **kwargs):
            self.redis_url = redis_url
            self.kwargs = kwargs
            self.published: list[tuple] = []
            self.connected = False
            self.closed = False
            FakeFanout.instance = self

        async def connect(self):
            self.connected = True

        async def close(self):
            self.closed = True

        async def publish(self, app_id, event):
            self.published.append((app_id, event))
            return 1

    class FakeConsumer:
        def __init__(self, settings, handler):
            self.settings = settings
            self.handler = handler
            self.started = False
            self.stopped = False
            FakeConsumer.instance = self

        def start(self, loop):
            self.started = True

        def stop(self):
            self.stopped = True

    async def fake_ensure_webhook_schema(*args, **kwargs):
        return None

    monkeypatch.setattr(main, "TelemetryStore", FakeStore)
    monkeypatch.setattr(main, "Fanout", FakeFanout)
    monkeypatch.setattr(main, "TelemetryConsumer", FakeConsumer)
    monkeypatch.setattr(
        main, "ensure_webhook_schema", fake_ensure_webhook_schema
    )

    app = FastAPI()
    app.state.settings = _settings(app_id="app-a")
    async with main.lifespan(app):
        wired = FakeConsumer.instance
        assert wired.started is True
        await wired.handler("app-a", item)

    assert FakeFanout.instance.connected is True
    assert FakeFanout.instance.published == [("app-a", item)]
    assert FakeStore.instance.write_calls == []
    assert wired.stopped is True
    assert FakeFanout.instance.closed is True
    assert FakeStore.instance.closed is True
