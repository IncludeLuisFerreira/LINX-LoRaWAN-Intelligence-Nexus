import asyncio
import json
import threading

import pytest

import telemetry_consumer.consumer as consumer_module
from telemetry_consumer.config import ConsumerSettings
from telemetry_consumer.consumer import RabbitConsumer


class FakeMessage:
    def __init__(self, body, routing_key=None):
        self.body = body
        self._method = (
            type("Method", (), {"routing_key": routing_key})()
            if routing_key is not None
            else None
        )
        self.acked = False
        self.rejected = False

    def ack(self):
        self.acked = True


class FakeChannel:
    def __init__(self):
        self.published = []

    def basic_publish(self, body, exchange, routing_key):
        self.published.append((body, exchange, routing_key))


class NackChannel(FakeChannel):
    def basic_publish(self, body, exchange, routing_key):
        self.published.append((body, exchange, routing_key))
        return False


class RaisingChannel(FakeChannel):
    def basic_publish(self, body, exchange, routing_key):
        self.published.append((body, exchange, routing_key))
        raise RuntimeError("dlq down")


async def _ok(envelope):
    return True


async def _always_fail(envelope):
    raise RuntimeError("db down")


VALID_ENVELOPE = {
    "app_id": "app-1",
    "dev_eui": "dev-1",
    "event_type": "up",
    "payload": {"temperature": 21.5},
    "timestamp": "2026-10-08T12:00:00Z",
}


def test_valid_envelope_is_acked():
    settings = ConsumerSettings(app_id="app-1", consumer_max_retries=1)
    consumer = RabbitConsumer(settings, None, _ok, channel=FakeChannel())
    message = FakeMessage(json.dumps(VALID_ENVELOPE).encode())
    consumer._handle_message(message)
    assert message.acked is True
    assert consumer.health()["processed"] == 1
    assert consumer.health()["dead_lettered"] == 0
    assert consumer.health()["reconnects"] == 0


def test_partial_envelope_goes_to_dlq_and_acks():
    channel = FakeChannel()
    settings = ConsumerSettings(app_id="app-1")
    consumer = RabbitConsumer(settings, None, _ok, channel=channel)
    message = FakeMessage(json.dumps({"app_id": "app-1"}).encode())
    consumer._handle_message(message)
    assert message.acked is True
    assert channel.published[0][2] == "linx.telemetry.app-1.dlq"
    assert consumer.health()["failed"] == 1
    assert consumer.health()["dead_lettered"] == 1


def test_retry_exhausted_goes_to_dlq_and_acks():
    channel = FakeChannel()
    settings = ConsumerSettings(app_id="app-1", consumer_max_retries=2)
    consumer = RabbitConsumer(settings, None, _always_fail, channel=channel)
    message = FakeMessage(json.dumps(VALID_ENVELOPE).encode())
    consumer._handle_message(message)
    assert message.acked is True
    assert channel.published[0][2] == "linx.telemetry.app-1.dlq"
    assert consumer.health()["failed"] == 1
    assert consumer.health()["dead_lettered"] == 1


def test_retry_count_is_initial_plus_max_retries():
    calls = {"n": 0}

    async def _fail(envelope):
        calls["n"] += 1
        raise RuntimeError("db down")

    settings = ConsumerSettings(
        app_id="app-1",
        consumer_max_retries=2,
        consumer_retry_backoff_seconds=0.0,
    )
    consumer = RabbitConsumer(settings, None, _fail, channel=FakeChannel())
    consumer._handle_message(FakeMessage(json.dumps(VALID_ENVELOPE).encode()))
    assert calls["n"] == 3


def test_retry_backoff_uses_jittered_exponential_delay(monkeypatch):
    delays = []
    monkeypatch.setattr(consumer_module.time, "sleep", delays.append)
    monkeypatch.setattr(
        consumer_module.random, "uniform", lambda low, high: high
    )

    async def _fail(envelope):
        raise RuntimeError("db down")

    settings = ConsumerSettings(
        app_id="app-1",
        consumer_max_retries=2,
        consumer_retry_backoff_seconds=1.0,
        consumer_retry_backoff_max_seconds=8.0,
    )
    consumer = RabbitConsumer(settings, None, _fail, channel=FakeChannel())

    with pytest.raises(RuntimeError):
        consumer._process_with_retry(VALID_ENVELOPE)

    assert delays == [1.0, 2.0]


def test_invalid_json_goes_to_dlq_and_acks():
    channel = FakeChannel()
    settings = ConsumerSettings(app_id="app-1")
    consumer = RabbitConsumer(settings, None, _ok, channel=channel)
    message = FakeMessage(b"not-json")
    consumer._handle_message(message)
    assert message.acked is True
    assert channel.published[0][2] == "linx.telemetry.app-1.dlq"


class FakeConnection:
    def __init__(self, url):
        self.url = url
        self.closed = False

    def channel(self):
        return FakeRealChannel()

    def close(self):
        self.closed = True


class FakeRealChannel:
    def __init__(self):
        self.closed = False
        self.confirms = False

    def enable_publisher_confirms(self):
        self.confirms = True


class FakeExchange:
    def __init__(self, channel, name, exchange_type=None, durable=False):
        self.channel = channel
        self.name = name
        self.exchange_type = exchange_type
        self.durable = durable
        self.declared = False

    def declare(self):
        self.declared = True


class FakeQueue:
    def __init__(self, channel, name, durable=False, auto_delete=False):
        self.channel = channel
        self.name = name
        self.durable = durable
        self.auto_delete = auto_delete
        self.declared = False
        self.bound = None
        self.bindings = []
        self.stop_called = False
        self.messages = []

    def declare(self):
        self.declared = True

    def bind(self, exchange, routing_key=None):
        self.bound = (exchange, routing_key)
        self.bindings.append((exchange, routing_key))

    def consume(self, no_ack=False, prefetch=None):
        for message in self.messages:
            yield message

    def stop_consuming(self):
        self.stop_called = True


def test_open_declares_topology(monkeypatch):
    monkeypatch.setattr(consumer_module.amqp, "Connection", FakeConnection)
    monkeypatch.setattr(consumer_module.amqp, "Exchange", FakeExchange)
    monkeypatch.setattr(consumer_module.amqp, "Queue", FakeQueue)
    settings = ConsumerSettings(app_id="app-1")
    consumer = RabbitConsumer(settings, None, _ok)
    consumer._open()
    assert consumer._is_connected() is True
    assert consumer._exchange.declared is True
    assert consumer._queue.declared is True
    assert consumer._dlq.declared is True
    assert consumer._queue.bound[1] == "application.app-1.#"
    assert consumer._canonical_queue.name == ("linx.telemetry.app-1.canonical")
    assert consumer._canonical_queue.declared is True
    assert consumer._canonical_exchange.name == "linx.telemetry.app-1.events"
    assert consumer._canonical_exchange.declared is True
    assert consumer._canonical_queue.bound[1] == "tenant.app-1.canonical"
    assert consumer._dlq.name == "linx.telemetry.app-1.dlq"
    assert consumer._channel.confirms is True


def test_canonical_message_is_normalized_and_persisted(monkeypatch):
    captured = {}

    async def handler(envelope):
        captured["envelope"] = envelope
        return True

    settings = ConsumerSettings(app_id="app-1")
    consumer = RabbitConsumer(settings, None, handler, channel=FakeChannel())
    canonical = {
        "event": "uplink",
        "event_id": "8f14e45fceea167a5a36dedd4bea2543",
        "provider": "ttn",
        "app_id": "app-1",
        "dev_eui": "aabbcc",
        "timestamp": "2026-12-12T10:00:00Z",
        "payload_raw": "AQIDBA==",
        "decoded": {"temperature": 21.5},
        "radio": {"rssi": -90, "snr": 7.5},
        "network_connection_id": "11111111-1111-4111-8111-111111111111",
    }
    message = FakeMessage(
        json.dumps(canonical).encode(),
        routing_key="tenant.app-1.canonical",
    )

    consumer._handle_message(message)

    assert message.acked is True
    envelope = captured["envelope"]
    assert envelope["app_id"] == "app-1"
    assert envelope["dev_eui"] == "aabbcc"
    assert envelope["event_type"] == "up"
    assert envelope["payload"] == {
        "temperature": 21.5,
        "payload_raw": "AQIDBA==",
        "provider": "ttn",
        "network_connection_id": "11111111-1111-4111-8111-111111111111",
    }
    assert envelope["rssi"] == -90
    assert envelope["snr"] == 7.5
    assert envelope["envelope_id"] == canonical["event_id"]


def test_malformed_canonical_message_goes_to_dlq():
    channel = FakeChannel()
    settings = ConsumerSettings(app_id="app-1")
    consumer = RabbitConsumer(settings, None, _ok, channel=channel)
    message = FakeMessage(
        json.dumps(
            {
                "app_id": "other-app",
                "event": "uplink",
                "dev_eui": "aabbcc",
                "timestamp": "2026-12-12T10:00:00Z",
                "payload_raw": "",
            }
        ).encode(),
        routing_key="tenant.app-1.canonical",
    )

    consumer._handle_message(message)

    assert message.acked is True
    assert channel.published[0][2] == "linx.telemetry.app-1.dlq"


def test_connect_retries_then_fails():
    settings = ConsumerSettings(
        app_id="app-1",
        rabbit_connect_max_attempts=2,
        rabbit_connect_backoff_seconds=0.0,
    )
    consumer = RabbitConsumer(settings, None, _ok)

    def boom():
        raise RuntimeError("no broker")

    consumer._open = boom
    assert consumer.connect() is False


class FakeAccessRefused(Exception):
    def __init__(self, reply_code=403):
        super().__init__("ACCESS_REFUSED - login was refused")
        self.reply_code = reply_code


def test_connect_logs_error_on_access_refused(caplog):
    settings = ConsumerSettings(
        app_id="app-1",
        rabbit_connect_max_attempts=1,
        rabbit_connect_backoff_seconds=0.0,
    )
    consumer = RabbitConsumer(settings, None, _ok)

    def boom():
        raise FakeAccessRefused()

    consumer._open = boom
    with caplog.at_level("ERROR"):
        assert consumer.connect() is False

    assert "acesso negado" in caplog.text
    assert consumer.health()["last_error"] is not None


def test_is_access_refused_detects_code_and_message():
    consumer = RabbitConsumer(ConsumerSettings(app_id="app-1"), None, _ok)
    assert consumer._is_access_refused(FakeAccessRefused()) is True
    assert (
        consumer._is_access_refused(Exception("ACCESS_REFUSED boom")) is True
    )
    assert consumer._is_access_refused(Exception("permission denied")) is False
    assert consumer._is_access_refused(Exception("offline")) is False


def test_connect_succeeds(monkeypatch):
    monkeypatch.setattr(consumer_module.amqp, "Connection", FakeConnection)
    monkeypatch.setattr(consumer_module.amqp, "Exchange", FakeExchange)
    monkeypatch.setattr(consumer_module.amqp, "Queue", FakeQueue)
    consumer = RabbitConsumer(ConsumerSettings(app_id="app-1"), None, _ok)
    assert consumer.connect() is True


def test_run_consumes_and_stops():
    consumer = RabbitConsumer(ConsumerSettings(app_id="app-1"), None, _ok)
    consumer._connection = FakeConnection("url")
    consumer._channel = FakeRealChannel()
    queue = FakeQueue(consumer._channel, consumer._settings.queue_name)
    message = FakeMessage(json.dumps(VALID_ENVELOPE).encode())
    queue.messages = [message]

    original_consume = queue.consume

    def consume(no_ack=False, prefetch=None):
        yield from original_consume(no_ack=no_ack, prefetch=prefetch)
        consumer._stop_event.set()

    queue.consume = consume
    consumer._queue = queue
    consumer._run()
    assert message.acked is True
    assert consumer.health()["processed"] == 1


def test_run_recovers_from_connection_loss():
    consumer = RabbitConsumer(
        ConsumerSettings(app_id="app-1", rabbit_connect_backoff_seconds=0.0),
        None,
        _ok,
    )
    consumer._connection = FakeConnection("url")
    consumer._channel = FakeRealChannel()

    class BadQueue:
        def consume(self, no_ack=False, prefetch=None):
            raise RuntimeError("lost")

    consumer._queue = BadQueue()
    calls = {"n": 0}

    def fake_connect():
        calls["n"] += 1
        consumer._stop_event.set()
        return False

    consumer.connect = fake_connect
    consumer._run()
    assert calls["n"] == 1
    assert consumer.health()["reconnects"] >= 1


def test_stop_signals_and_closes():
    consumer = RabbitConsumer(ConsumerSettings(app_id="app-1"), None, _ok)
    connection = FakeConnection("url")
    queue = FakeQueue(None, "queue")
    consumer._connection = connection
    consumer._queue = queue
    consumer.stop()
    assert consumer._stop_event.is_set() is True
    assert queue.stop_called is True
    assert connection.closed is True


def test_start_spawns_daemon_thread():
    consumer = RabbitConsumer(ConsumerSettings(app_id="app-1"), None, _ok)
    started = threading.Event()

    def fake_run():
        started.set()

    consumer._run = fake_run
    consumer.start()
    assert started.wait(2) is True
    assert consumer._thread is not None
    assert consumer._thread.daemon is True


def test_close_swallows_errors():
    consumer = RabbitConsumer(ConsumerSettings(app_id="app-1"), None, _ok)

    class BadConnection:
        closed = False

        def close(self):
            raise RuntimeError("boom")

    consumer._connection = BadConnection()
    consumer.close()
    assert consumer._connection is None


def test_dead_letter_without_channel_leaves_unacked():
    consumer = RabbitConsumer(ConsumerSettings(app_id="app-1"), None, _ok)
    message = FakeMessage(b"not-json")
    consumer._handle_message(message)
    assert message.acked is False
    assert consumer.health()["last_error"] is not None


def test_dead_letter_nack_leaves_unacked():
    channel = NackChannel()
    consumer = RabbitConsumer(
        ConsumerSettings(app_id="app-1"), None, _ok, channel=channel
    )
    message = FakeMessage(b"not-json")
    consumer._handle_message(message)
    assert message.acked is False
    assert len(channel.published) == 1


def test_dead_letter_publish_error_leaves_unacked():
    channel = RaisingChannel()
    consumer = RabbitConsumer(
        ConsumerSettings(app_id="app-1"), None, _always_fail, channel=channel
    )
    message = FakeMessage(json.dumps(VALID_ENVELOPE).encode())
    consumer._handle_message(message)
    assert message.acked is False
    assert len(channel.published) == 1


def test_parse_rejects_invalid_payloads():
    consumer = RabbitConsumer(ConsumerSettings(app_id="app-1"), None, _ok)
    assert consumer._parse(b"[1, 2]") is None
    assert consumer._parse(b'{"dev_eui": "x"}') is None
    assert consumer._parse(b"not-json") is None
    assert consumer._parse(b'{"app_id": "x"}') is None
    assert consumer._parse(json.dumps(VALID_ENVELOPE).encode()) == (
        VALID_ENVELOPE
    )


def test_handler_runs_on_provided_loop():
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    try:
        consumer = RabbitConsumer(
            ConsumerSettings(app_id="app-1"),
            loop,
            _ok,
            channel=FakeChannel(),
        )
        message = FakeMessage(json.dumps(VALID_ENVELOPE).encode())
        consumer._handle_message(message)
        assert message.acked is True
        assert consumer.health()["processed"] == 1
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=5)
        loop.close()


def test_handler_timeout_triggers_retry_and_dlq():
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()

    async def _slow(envelope):
        await asyncio.sleep(0.5)
        return True

    try:
        channel = FakeChannel()
        settings = ConsumerSettings(
            app_id="app-1",
            consumer_max_retries=0,
            consumer_handler_timeout_seconds=0.01,
        )
        consumer = RabbitConsumer(settings, loop, _slow, channel=channel)
        message = FakeMessage(json.dumps(VALID_ENVELOPE).encode())
        consumer._handle_message(message)
        assert channel.published[0][2] == "linx.telemetry.app-1.dlq"
        assert consumer.health()["failed"] == 1
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=5)
        loop.close()


def test_dead_letter_publishes_to_tenant_dlx_not_default_exchange():
    channel = FakeChannel()
    settings = ConsumerSettings(app_id="app-1")
    consumer = RabbitConsumer(settings, None, _ok, channel=channel)
    message = FakeMessage(b"not-json")
    consumer._handle_message(message)
    # Publish na DLQ precisa ir para a DLX nomeada do tenant (casa o regex de
    # permissao). Publicar no default exchange ("") e negado pelo broker
    # (write em amq.default) e causa loop de redelivery.
    assert channel.published[0][1] == "linx.telemetry.app-1.dlx"
    assert channel.published[0][2] == "linx.telemetry.app-1.dlq"


def test_open_declares_dlx_and_binds_dlq(monkeypatch):
    monkeypatch.setattr(consumer_module.amqp, "Connection", FakeConnection)
    monkeypatch.setattr(consumer_module.amqp, "Exchange", FakeExchange)
    monkeypatch.setattr(consumer_module.amqp, "Queue", FakeQueue)
    settings = ConsumerSettings(app_id="app-1")
    consumer = RabbitConsumer(settings, None, _ok)
    consumer._open()
    assert consumer._dlx.declared is True
    assert consumer._dlx.name == "linx.telemetry.app-1.dlx"
    assert consumer._dlq.bound is not None
    assert consumer._dlq.bound[0].name == "linx.telemetry.app-1.dlx"
    assert consumer._canonical_exchange.declared is True
    assert consumer._canonical_queue.bound[1] == "tenant.app-1.canonical"
