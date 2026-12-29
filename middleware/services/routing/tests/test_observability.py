"""Métricas EMF do roteamento (EMF sem PII/cardinalidade)."""

from __future__ import annotations

import io
import json
import queue
from types import SimpleNamespace

from linx_shared.observability.emf import EmfEmitter

from routing import publisher as publisher_module
from routing.consumer import MqttConsumer
from routing.publisher import RabbitPublisher


def _names(stream: io.StringIO) -> set[str]:
    names: set[str] = set()
    for line in stream.getvalue().splitlines():
        record = json.loads(line)
        assert record["Service"] == "routing"
        for directive in record["_aws"]["CloudWatchMetrics"]:
            assert set(directive["Dimensions"]) <= {
                "Service",
                "TenantId",
                "AppId",
            }
            for metric in directive["Metrics"]:
                names.add(metric["Name"])
        assert "devA" not in line
        assert "dev_eui" not in line
    return names


def test_routing_consumer_emite_consumido_e_rejeitado():
    stream = io.StringIO()
    out_queue = queue.Queue()
    consumer = MqttConsumer(
        broker_host="h",
        broker_port=1883,
        topic="application/+/device/+/event/up",
        qos=1,
        max_payload_bytes=65536,
        out_queue=out_queue,
        emitter=EmfEmitter("routing", stream=stream),
    )
    message = SimpleNamespace(
        topic="application/app1/device/devA/event/up",
        mid=1,
        qos=1,
        payload=json.dumps(
            {"object": {"t": 20}, "time": "2026-10-08T12:00:00Z"}
        ).encode(),
    )
    consumer.client = SimpleNamespace(ack=lambda *_: None)
    consumer.on_message(None, None, message)
    assert out_queue.qsize() == 1

    invalid = SimpleNamespace(
        topic="application/app1/device/devA/event/up",
        mid=2,
        qos=1,
        payload=b"not-json",
    )
    consumer.on_message(None, None, invalid)
    assert {"RoutingConsumed", "RoutingRejected"} <= _names(stream)


def test_routing_publisher_emite_publicado(monkeypatch):
    class FakeMessage:
        def __init__(self, channel, body, properties=None):
            self.body = body
            self.properties = properties

        def publish(self, exchange, routing_key):
            return True

    class FakeAmqp:
        Message = FakeMessage

        @staticmethod
        def Connection(url):
            conn = SimpleNamespace(channel=lambda: _FakeChannel())
            conn.close = lambda: None
            return conn

        @staticmethod
        def Exchange(channel, name, exchange_type="topic", durable=True):
            return SimpleNamespace(name=name, declare=lambda: None)

        @staticmethod
        def Queue(channel, name, durable=True, auto_delete=False):
            class Q:
                def declare(self):
                    return None

                def bind(self, *args, **kwargs):
                    return None

            return Q()

    class _FakeChannel:
        def enable_publisher_confirms(self):
            return None

    monkeypatch.setattr(publisher_module, "amqp", FakeAmqp)
    stream = io.StringIO()
    pub = RabbitPublisher(
        "amqp://h",
        "linx.telemetry",
        emitter=EmfEmitter("routing", stream=stream),
    )
    assert pub.publish(
        "application.app1.device.devA.up",
        {"payload": {"t": 20}},
    )
    assert "RoutingPublished" in _names(stream)
