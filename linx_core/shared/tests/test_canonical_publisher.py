"""Testes do publisher e da topologia canônica RabbitMQ (#376)."""

import uuid
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from linx_shared.messaging.events import (
    canonical_exchange,
    canonical_queue,
    canonical_routing_key,
)
from linx_shared.messaging.pika_adapter import PikaPublisher
from linx_shared.messaging.publisher import CanonicalEventPublisher
from linx_shared.messaging.topology import (
    canonical_topology,
    declare_canonical_topology,
)
from linx_shared.schemas.canonical_event import (
    CanonicalUplinkEvent,
    RadioInfo,
)

APP_ID = "3a4b5c6d-1e2f-4a5b-8c7d-9e0f1a2b3c4d"


class FakePublisher:
    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.declarations: list[str] = []
        self.order: list[str] = []
        self.closed = False

    def declare_canonical_topology(self, app_id: str) -> None:
        self.declarations.append(app_id)
        self.order.append("declare")

    def publish(
        self,
        exchange: str,
        routing_key: str,
        payload: dict,
        *,
        message_id: str | None = None,
    ) -> None:
        self.calls.append((exchange, routing_key, payload, message_id))
        self.order.append("publish")

    def publish_raw(
        self,
        exchange: str,
        routing_key: str,
        body: bytes,
        *,
        message_id: str | None = None,
    ) -> None:
        self.calls.append((exchange, routing_key, body, message_id))

    def close(self) -> None:
        self.closed = True


def _event(app_id: str = APP_ID) -> CanonicalUplinkEvent:
    return CanonicalUplinkEvent(
        event="uplink",
        event_id=uuid.uuid4(),
        provider="ttn",
        app_id=uuid.UUID(app_id),
        dev_eui="0102030405060708",
        timestamp=datetime.now(timezone.utc),
        payload_raw="AQIDBA==",
        decoded={"temperature": 21.5},
        radio=RadioInfo(rssi=-95, snr=7.5, gateway_id="gw-01"),
        network_connection_id=uuid.uuid4(),
    )


def test_routing_key_derivation() -> None:
    assert canonical_routing_key(APP_ID) == f"tenant.{APP_ID}.canonical"
    assert canonical_queue(APP_ID) == f"linx.telemetry.{APP_ID}.canonical"


def test_canonical_exchange_is_namespaced_by_app() -> None:
    assert canonical_exchange(APP_ID) == f"linx.telemetry.{APP_ID}.events"
    assert canonical_queue(APP_ID) == f"linx.telemetry.{APP_ID}.canonical"
    assert canonical_routing_key(APP_ID) == f"tenant.{APP_ID}.canonical"


def test_canonical_exchange_rejects_blank_app_id() -> None:
    with pytest.raises(ValueError):
        canonical_exchange("   ")


def test_topology_derivation() -> None:
    topology = canonical_topology(APP_ID)

    assert topology.exchange == f"linx.telemetry.{APP_ID}.events"
    assert topology.exchange_type == "topic"
    assert topology.durable is True
    assert topology.routing_key == f"tenant.{APP_ID}.canonical"
    assert topology.queue == f"linx.telemetry.{APP_ID}.canonical"
    assert topology.binding_key == f"tenant.{APP_ID}.canonical"


def test_publish_uses_canonical_exchange_and_key() -> None:
    fake = FakePublisher()
    event = _event()

    CanonicalEventPublisher(fake).publish(event)

    assert len(fake.calls) == 1
    exchange, routing_key, payload, message_id = fake.calls[0]
    assert exchange == f"linx.telemetry.{APP_ID}.events"
    assert routing_key == f"tenant.{APP_ID}.canonical"
    assert message_id == str(event.event_id)
    assert payload["event"] == "uplink"
    assert payload["dev_eui"] == event.dev_eui
    assert payload["network_connection_id"] == str(event.network_connection_id)


def test_publish_body_is_canonical_only() -> None:
    fake = FakePublisher()
    event = _event()
    # O publisher só serializa o evento canônico, nunca o payload bruto.
    CanonicalEventPublisher(fake).publish(event)

    _, _, payload, _ = fake.calls[0]
    assert set(payload) == {
        "event",
        "event_id",
        "provider",
        "app_id",
        "dev_eui",
        "timestamp",
        "payload_raw",
        "decoded",
        "radio",
        "network_connection_id",
    }
    assert "uplink_message" not in payload
    assert "rxInfo" not in payload


def test_publish_declares_topology_before_publishing() -> None:
    fake = FakePublisher()
    event = _event()

    CanonicalEventPublisher(fake).publish(event)

    assert fake.declarations == [APP_ID]
    assert fake.order == ["declare", "publish"]


def test_publish_accepts_explicit_topology_declarer() -> None:
    fake = FakePublisher()
    declared: list[str] = []

    CanonicalEventPublisher(fake, topology_declarer=declared.append).publish(
        _event()
    )

    assert declared == [APP_ID]
    assert len(fake.calls) == 1


class _FakeChannel:
    is_open = True

    def __init__(self) -> None:
        self.exchanges: list[dict] = []
        self.queues: list[dict] = []
        self.bindings: list[dict] = []

    def confirm_delivery(self, callback) -> None:
        self.confirm_callback = callback

    def add_on_return_callback(self, callback) -> None:
        self.return_callback = callback

    def exchange_declare(self, **kwargs) -> None:
        self.exchanges.append(kwargs)

    def queue_declare(self, **kwargs) -> None:
        self.queues.append(kwargs)

    def queue_bind(self, **kwargs) -> None:
        self.bindings.append(kwargs)


def test_pika_publisher_declares_canonical_topology() -> None:
    channel = _FakeChannel()
    publisher = PikaPublisher("amqp://guest:guest@localhost:5672/")
    publisher._channel = channel
    setattr(
        publisher,
        "_manager",
        SimpleNamespace(
            is_open=True,
            connect=lambda: SimpleNamespace(channel=lambda: channel),
            close=lambda: None,
        ),
    )

    publisher.declare_canonical_topology(APP_ID)

    assert channel.exchanges == [
        {
            "exchange": f"linx.telemetry.{APP_ID}.events",
            "exchange_type": "topic",
            "durable": True,
        }
    ]
    assert channel.queues == [
        {"queue": f"linx.telemetry.{APP_ID}.canonical", "durable": True}
    ]
    assert channel.bindings == [
        {
            "queue": f"linx.telemetry.{APP_ID}.canonical",
            "exchange": f"linx.telemetry.{APP_ID}.events",
            "routing_key": f"tenant.{APP_ID}.canonical",
        }
    ]


def test_declare_canonical_topology_derives_names() -> None:
    channel = _FakeChannel()

    topology = declare_canonical_topology(channel, APP_ID)

    assert topology.exchange == f"linx.telemetry.{APP_ID}.events"
    assert topology.queue == f"linx.telemetry.{APP_ID}.canonical"
    assert topology.binding_key == f"tenant.{APP_ID}.canonical"
    assert len(channel.exchanges) == 1
    assert len(channel.queues) == 1
    assert len(channel.bindings) == 1


def test_close_closes_underlying_publisher() -> None:
    fake = FakePublisher()
    publisher = CanonicalEventPublisher(fake)

    publisher.close()

    assert fake.closed is True
