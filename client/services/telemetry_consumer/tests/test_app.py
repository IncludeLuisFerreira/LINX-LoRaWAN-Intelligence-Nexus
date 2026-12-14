import asyncio

import pytest
from fastapi.testclient import TestClient

from telemetry_consumer.app import create_app
from telemetry_consumer.config import ConsumerSettings
from telemetry_consumer.rules_engine import Rule
from telemetry_consumer.violation_reporter import (
    ViolationReporterStats,
    build_violation_id,
)


class FakePool:
    def __init__(self, *, ping=1, error=None):
        self._ping = ping
        self._error = error

    async def fetchval(self, query):
        if self._error is not None:
            raise self._error
        return self._ping

    async def close(self):
        pass


class FakeConsumer:
    connected = True

    def __init__(self, *args, **kwargs):
        self.started = False
        self.stopped = False

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True

    def health(self):
        return {
            "rabbitmq_connected": self.connected,
            "processed": 2,
            "failed": 0,
            "dead_lettered": 1,
            "reconnects": 1,
            "last_processed_at": "2026-10-08T12:00:00Z",
            "last_error": None,
        }


class DisconnectedConsumer(FakeConsumer):
    connected = False


class LeakyConsumer(FakeConsumer):
    def health(self):
        data = super().health()
        data["last_error"] = (
            "amqp://tenant.secret-user:secret-pass@rabbitmq:5672/%2f"
        )
        return data


async def _fake_pool_factory(**kwargs):
    return FakePool()


async def _failing_pool_factory(**kwargs):
    raise RuntimeError("db down")


async def _broken_ping_pool_factory(**kwargs):
    return FakePool(error=RuntimeError("db down"))


async def _timeout_ping_pool_factory(**kwargs):
    return FakePool(error=asyncio.TimeoutError())


async def _fake_probe(**kwargs):
    return True


async def _failing_probe(**kwargs):
    return False


def test_health_reports_consumer_state():
    app = create_app(
        pool_factory=_fake_pool_factory,
        consumer_factory=FakeConsumer,
        db_probe=_fake_probe,
    )
    with TestClient(app) as client:
        response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["db"] is True
    assert body["mqtt"] is True
    assert body["db_ok"] == body["db"]
    assert body["rabbitmq_connected"] == body["mqtt"]
    assert body["processed"] == 2
    assert body["failed"] == 0
    assert body["dead_lettered"] == 1
    assert body["reconnects"] == 1
    assert body["last_processed_at"] == "2026-10-08T12:00:00Z"
    assert body["ws_connections"] == 0


def test_health_returns_503_when_db_unavailable():
    app = create_app(
        pool_factory=_failing_pool_factory,
        consumer_factory=FakeConsumer,
        db_probe=_failing_probe,
    )
    with TestClient(app) as client:
        response = client.get("/health")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "degraded"
    assert body["db"] is False
    assert body["mqtt"] is True


def test_health_returns_503_when_db_ping_fails():
    app = create_app(
        pool_factory=_broken_ping_pool_factory,
        consumer_factory=FakeConsumer,
        db_probe=_failing_probe,
    )
    with TestClient(app) as client:
        response = client.get("/health")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "degraded"
    assert body["db"] is False
    assert body["mqtt"] is True


def test_health_recovers_pool_without_message_traffic():
    calls = {"count": 0}

    async def flaky_factory(**kwargs):
        calls["count"] += 1
        if calls["count"] == 1:
            raise RuntimeError("db down at startup")
        return FakePool()

    app = create_app(
        pool_factory=flaky_factory,
        consumer_factory=FakeConsumer,
        db_probe=_fake_probe,
    )
    with TestClient(app) as client:
        response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["db"] is True
    assert calls["count"] == 2


def test_health_uses_probe_when_pool_ping_times_out():
    app = create_app(
        pool_factory=_timeout_ping_pool_factory,
        consumer_factory=FakeConsumer,
        db_probe=_fake_probe,
    )
    with TestClient(app) as client:
        response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["db"] is True


def test_health_returns_503_when_timeout_and_probe_fail():
    app = create_app(
        pool_factory=_timeout_ping_pool_factory,
        consumer_factory=FakeConsumer,
        db_probe=_failing_probe,
    )
    with TestClient(app) as client:
        response = client.get("/health")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "degraded"
    assert body["db"] is False


def test_health_does_not_expose_consumer_last_error():
    app = create_app(
        pool_factory=_fake_pool_factory,
        consumer_factory=LeakyConsumer,
        db_probe=_fake_probe,
    )
    with TestClient(app) as client:
        response = client.get("/health")
    body = response.json()
    assert "last_error" not in body
    assert "secret-pass" not in response.text
    assert "tenant.secret-user" not in response.text


def test_health_returns_503_when_consumer_disconnected():
    app = create_app(
        pool_factory=_fake_pool_factory,
        consumer_factory=DisconnectedConsumer,
        db_probe=_fake_probe,
    )
    with TestClient(app) as client:
        response = client.get("/health")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "degraded"
    assert body["db"] is True
    assert body["mqtt"] is False


def test_lifespan_starts_and_stops_consumer():
    events = {}

    class TrackingConsumer(FakeConsumer):
        def start(self):
            events["started"] = True

        def stop(self):
            events["stopped"] = True

    app = create_app(
        pool_factory=_fake_pool_factory, consumer_factory=TrackingConsumer
    )
    with TestClient(app):
        assert events.get("started") is True
    assert events.get("stopped") is True


class InsertPool:
    def __init__(self, *, status="INSERT 0 1", rows=()):
        self.executed = []
        self.status = status
        self.rows = list(rows)
        self.rule_queries = []

    def acquire(self):
        pool = self

        class _Ctx:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def execute(self, query, *args):
                pool.executed.append(args)
                return pool.status

            async def fetch(self, query, *args):
                pool.rule_queries.append((query, args))
                return pool.rows

        return _Ctx()

    async def fetchval(self, query):
        return 1

    async def close(self):
        pass


class FixedRulesRepository:
    def __init__(self, rules):
        self.rules = list(rules)
        self.calls = []

    async def rules_for(self, pool, app_id):
        self.calls.append(app_id)
        return list(self.rules)


class BrokenRulesRepository:
    def __init__(self):
        self.calls = 0

    async def rules_for(self, pool, app_id):
        self.calls += 1
        raise RuntimeError("rules unavailable")


class RecordingViolationReporter:
    def __init__(self, *, error=None):
        self.calls = []
        self.error = error
        self.closed = False
        self.stats = ViolationReporterStats()

    def report(self, violation, *, violation_id):
        if self.error is not None:
            raise self.error
        self.calls.append((violation, violation_id))
        self.stats.reported += 1
        return True

    def close(self):
        self.closed = True


class RecordingWebSocket:
    def __init__(self):
        self.messages = []

    async def send_json(self, message):
        self.messages.append(message)


async def test_handler_persists_and_broadcasts():
    captured = {}
    pool = InsertPool()

    class CapturingConsumer(FakeConsumer):
        def __init__(self, settings, loop, handler, *args, **kwargs):
            super().__init__()
            captured["handler"] = handler

    async def pool_factory(**kwargs):
        return pool

    app = create_app(
        pool_factory=pool_factory, consumer_factory=CapturingConsumer
    )
    with TestClient(app):
        ws = RecordingWebSocket()
        await app.state.broadcaster.register(ws)
        result = await captured["handler"](
            {
                "app_id": "app-abc123",
                "dev_eui": "dev1",
                "event_type": "reading",
                "payload": {"temperature": 21},
                "timestamp": "2026-10-08T12:00:00Z",
            }
        )
        assert result is True
        assert len(pool.executed) == 1
        assert len(ws.messages) == 1
        record = ws.messages[0]
        assert record["dev_eui"] == "dev1"
        assert record["time"] == "2026-10-08T12:00:00Z"
        assert record["rssi"] is None
        assert record["snr"] is None


ENVELOPE = {
    "app_id": "app-abc123",
    "dev_eui": "dev1",
    "event_type": "reading",
    "payload": {"temperature": 21},
    "timestamp": "2026-10-08T12:00:00Z",
}


async def test_lazy_pool_recovery_recreates_pool():
    captured = {}
    state = {"calls": 0}

    async def flaky_factory(**kwargs):
        state["calls"] += 1
        if state["calls"] < 3:
            raise RuntimeError("db down")
        return InsertPool()

    class CapturingConsumer(FakeConsumer):
        def __init__(self, settings, loop, handler, *args, **kwargs):
            super().__init__()
            captured["handler"] = handler

    app = create_app(
        pool_factory=flaky_factory, consumer_factory=CapturingConsumer
    )
    with TestClient(app):
        assert app.state.db_pool is None
        with pytest.raises(RuntimeError):
            await captured["handler"](ENVELOPE)
        assert app.state.db_pool is None
        assert await captured["handler"](ENVELOPE) is True
        assert app.state.db_pool is not None
    assert state["calls"] == 3


def make_rule(**overrides):
    data = {
        "id": "rule-1",
        "app_id": "app-abc123",
        "sensor_field": "temperature",
        "operator": ">",
        "threshold": 40.0,
        "action_type": "notification",
    }
    data.update(overrides)
    return Rule(**data)


def build_capturing_app(
    *,
    pool=None,
    rules_repository=None,
    settings=None,
    violation_reporter=None,
):
    captured = {}
    database = pool if pool is not None else InsertPool()

    class CapturingConsumer(FakeConsumer):
        def __init__(self, consumer_settings, loop, handler, *a, **kw):
            super().__init__()
            captured["handler"] = handler

    async def pool_factory(**kwargs):
        return database

    app = create_app(
        settings,
        pool_factory=pool_factory,
        consumer_factory=CapturingConsumer,
        db_probe=_fake_probe,
        rules_repository=rules_repository,
        violation_reporter=violation_reporter,
    )
    return app, captured, database


async def test_handler_rejects_envelope_from_another_app():
    repository = FixedRulesRepository([make_rule()])
    app, captured, pool = build_capturing_app(rules_repository=repository)
    with TestClient(app):
        with pytest.raises(ValueError):
            await captured["handler"]({**ENVELOPE, "app_id": "app-other"})
    assert pool.executed == []
    assert repository.calls == []


async def test_handler_evaluates_rules_only_when_inserted():
    repository = FixedRulesRepository([make_rule()])
    app, captured, pool = build_capturing_app(rules_repository=repository)
    hot = {**ENVELOPE, "payload": {"temperature": 55.0}}
    with TestClient(app) as client:
        assert await captured["handler"](hot) is True
        response = client.get("/health")
    assert len(pool.executed) == 1
    assert repository.calls == ["app-abc123"]
    body = response.json()
    assert body["status"] == "ok"
    assert body["violations"] == 1
    assert body["rules_evaluated"] == 1
    assert body["rule_errors"] == 0


async def test_handler_does_not_evaluate_rules_on_duplicate():
    repository = FixedRulesRepository([make_rule()])
    app, captured, pool = build_capturing_app(
        pool=InsertPool(status="INSERT 0 0"),
        rules_repository=repository,
    )
    with TestClient(app):
        assert await captured["handler"](ENVELOPE) is False
    assert len(pool.executed) == 1
    assert repository.calls == []


async def test_handler_survives_rules_repository_failure():
    repository = BrokenRulesRepository()
    app, captured, _ = build_capturing_app(rules_repository=repository)
    with TestClient(app):
        assert await captured["handler"](ENVELOPE) is True
    assert repository.calls == 1


async def test_handler_skips_rules_when_disabled():
    repository = FixedRulesRepository([make_rule()])
    app, captured, pool = build_capturing_app(
        rules_repository=repository,
        settings=ConsumerSettings(rules_enabled=False),
    )
    with TestClient(app):
        assert await captured["handler"](ENVELOPE) is True
    assert len(pool.executed) == 1
    assert repository.calls == []


async def test_handler_ignores_non_violating_rules():
    repository = FixedRulesRepository([make_rule(threshold=60.0)])
    app, captured, _ = build_capturing_app(rules_repository=repository)
    with TestClient(app) as client:
        assert await captured["handler"](ENVELOPE) is True
        body = client.get("/health").json()
    assert body["violations"] == 0
    assert body["rules_evaluated"] == 1


async def test_handler_reports_violation_to_control_api():
    repository = FixedRulesRepository([make_rule()])
    reporter = RecordingViolationReporter()
    app, captured, _ = build_capturing_app(
        rules_repository=repository,
        violation_reporter=reporter,
    )
    hot = {**ENVELOPE, "payload": {"temperature": 55.0}}

    with TestClient(app) as client:
        assert await captured["handler"](hot) is True
        body = client.get("/health").json()

    assert len(reporter.calls) == 1
    violation, violation_id = reporter.calls[0]
    assert violation.rule_id == "rule-1"
    assert violation.dev_eui == "dev1"
    assert violation.value == 55.0
    assert violation_id == build_violation_id(
        app_id="app-abc123",
        rule_id="rule-1",
        dev_eui="dev1",
        timestamp=ENVELOPE["timestamp"],
        event_type=ENVELOPE["event_type"],
    )
    assert body["alerts_reported"] == 1
    assert body["alerts_report_failed"] == 0
    assert reporter.closed is True


async def test_handler_does_not_report_violation_on_duplicate():
    repository = FixedRulesRepository([make_rule()])
    reporter = RecordingViolationReporter()
    app, captured, _ = build_capturing_app(
        pool=InsertPool(status="INSERT 0 0"),
        rules_repository=repository,
        violation_reporter=reporter,
    )

    with TestClient(app):
        assert await captured["handler"](ENVELOPE) is False

    assert reporter.calls == []


async def test_handler_survives_violation_report_failure():
    repository = FixedRulesRepository([make_rule()])
    reporter = RecordingViolationReporter(error=RuntimeError("gRPC down"))
    app, captured, _ = build_capturing_app(
        rules_repository=repository,
        violation_reporter=reporter,
    )
    hot = {**ENVELOPE, "payload": {"temperature": 55.0}}

    with TestClient(app):
        assert await captured["handler"](hot) is True

    assert reporter.calls == []


async def test_handler_reports_every_violation_in_parallel():
    rules = [
        make_rule(id="rule-1"),
        make_rule(id="rule-2"),
        make_rule(id="rule-3"),
    ]
    repository = FixedRulesRepository(rules)
    reporter = RecordingViolationReporter()
    app, captured, _ = build_capturing_app(
        rules_repository=repository,
        violation_reporter=reporter,
    )
    hot = {**ENVELOPE, "payload": {"temperature": 55.0}}

    with TestClient(app) as client:
        assert await captured["handler"](hot) is True
        body = client.get("/health").json()

    assert {call[0].rule_id for call in reporter.calls} == {
        "rule-1",
        "rule-2",
        "rule-3",
    }
    assert body["alerts_reported"] == 3
    assert body["alerts_report_failed"] == 0
