import logging

import grpc
import pytest
from linx_shared.grpc import linx_agent_pb2, linx_agent_pb2_grpc

from telemetry_consumer.config import ConsumerSettings
from telemetry_consumer.rules_engine import RuleViolation
from telemetry_consumer.violation_reporter import (
    ViolationReporter,
    build_violation_id,
    format_message,
)

TOKEN = "a" * 32


def make_violation(**overrides):
    data = {
        "rule_id": "rule-1",
        "app_id": "app-abc123",
        "dev_eui": "dev1",
        "sensor_field": "lux",
        "operator": ">",
        "threshold": 100.0,
        "value": 123.0,
        "action_type": "notification",
    }
    data.update(overrides)
    return RuleViolation(**data)


class FakeStub:
    def __init__(self, *, ack=None, error=None):
        self.ack = ack
        self.error = error
        self.calls = []

    def ReportViolation(self, request, timeout=None, metadata=None):
        self.calls.append((request, timeout, metadata))
        if self.error is not None:
            raise self.error
        if self.ack is not None:
            return self.ack
        return linx_agent_pb2.Ack(ok=True)


class FakeRpcError(grpc.RpcError):
    pass


def build_reporter(stub):
    return ViolationReporter(
        target="control_api:50051",
        token=TOKEN,
        timeout=3.0,
        stub=stub,
    )


def test_build_violation_id_is_stable_for_the_same_event():
    first = build_violation_id(
        app_id="app-1",
        rule_id="rule-1",
        dev_eui="dev1",
        timestamp="2026-12-13T12:00:00Z",
        event_type="reading",
    )
    second = build_violation_id(
        app_id="app-1",
        rule_id="rule-1",
        dev_eui="dev1",
        timestamp="2026-12-13T12:00:00Z",
        event_type="reading",
    )

    assert first == second


@pytest.mark.parametrize(
    "overrides",
    [
        {"app_id": "app-2"},
        {"rule_id": "rule-2"},
        {"dev_eui": "dev2"},
        {"timestamp": "2026-12-13T12:00:01Z"},
        {"event_type": "status"},
    ],
)
def test_build_violation_id_changes_with_event_identity(overrides):
    base = {
        "app_id": "app-1",
        "rule_id": "rule-1",
        "dev_eui": "dev1",
        "timestamp": "2026-12-13T12:00:00Z",
        "event_type": "reading",
    }
    baseline = build_violation_id(**base)
    changed = build_violation_id(**{**base, **overrides})

    assert baseline != changed


def test_format_message_includes_value_and_threshold():
    message = format_message(make_violation())

    assert "lux" in message
    assert "100.0" in message
    assert "123.0" in message


def test_report_sends_expected_violation_and_token():
    stub = FakeStub()
    reporter = build_reporter(stub)
    violation = make_violation()
    violation_id = "0f9d0b3e-7f30-5a3c-9b4e-3f0d1f1c2a10"

    assert reporter.report(violation, violation_id=violation_id) is True

    request, timeout, metadata = stub.calls[0]
    assert request.rule_id == "rule-1"
    assert request.dev_eui == "dev1"
    assert request.violation_id == violation_id
    assert request.message == "lux > 100.0 (valor 123.0)"
    assert timeout == 3.0
    assert metadata == (("authorization", f"Bearer {TOKEN}"),)
    assert reporter.stats.snapshot() == {"reported": 1, "failed": 0}


def test_report_counts_rpc_error_without_raising():
    reporter = build_reporter(FakeStub(error=FakeRpcError("unavailable")))

    assert reporter.report(make_violation(), violation_id="v1") is False
    assert reporter.stats.snapshot() == {"reported": 0, "failed": 1}


def test_report_counts_rejected_ack_without_raising():
    ack = linx_agent_pb2.Ack(ok=False, error="rule not found")
    reporter = build_reporter(FakeStub(ack=ack))

    assert reporter.report(make_violation(), violation_id="v1") is False
    assert reporter.stats.snapshot() == {"reported": 0, "failed": 1}


def test_report_counts_unexpected_error_without_raising():
    reporter = build_reporter(FakeStub(error=ValueError("boom")))

    assert reporter.report(make_violation(), violation_id="v1") is False
    assert reporter.stats.snapshot() == {"reported": 0, "failed": 1}


def test_from_settings_silent_when_only_target_is_set(caplog):
    settings = ConsumerSettings(control_api_grpc_target="control_api:50051")

    with caplog.at_level(logging.WARNING):
        assert ViolationReporter.from_settings(settings) is None

    assert not caplog.records


def test_from_settings_warns_when_only_token_is_set(caplog):
    settings = ConsumerSettings(agent_report_token=TOKEN)

    with caplog.at_level(logging.WARNING):
        assert ViolationReporter.from_settings(settings) is None

    assert any("AGENT_REPORT_TOKEN" in rec.message for rec in caplog.records)


def test_from_settings_requires_target_and_token():
    assert ViolationReporter.from_settings(ConsumerSettings()) is None

    settings = ConsumerSettings(agent_report_token=TOKEN)
    assert ViolationReporter.from_settings(settings) is None

    settings = ConsumerSettings(control_api_grpc_target="control_api:50051")
    assert ViolationReporter.from_settings(settings) is None


def test_from_settings_refuses_plaintext_without_explicit_opt_in():
    settings = ConsumerSettings(
        control_api_grpc_target="control_api:50051",
        agent_report_token=TOKEN,
    )

    assert ViolationReporter.from_settings(settings) is None


def test_from_settings_enables_insecure_reporting_when_allowed():
    settings = ConsumerSettings(
        control_api_grpc_target="control_api:50051",
        agent_report_token=TOKEN,
        control_api_grpc_allow_insecure=True,
    )

    reporter = ViolationReporter.from_settings(settings)

    assert reporter is not None
    reporter.close()


def test_from_settings_requires_complete_mtls_configuration(
    monkeypatch,
):
    monkeypatch.setenv("RABBIT_URL", "amqp://tenant:secret@localhost:5672/%2f")
    monkeypatch.setenv("DB_PASSWORD", "tenant-real-pass")
    monkeypatch.setenv("CONTROL_API_GRPC_CA_CERT_PATH", "/tmp/ca.pem")

    with pytest.raises(ValueError, match="mTLS parcial"):
        ConsumerSettings(_env_file=None)


def test_reporter_rejects_partial_tls_configuration():
    with pytest.raises(ValueError, match="mTLS parcial"):
        ViolationReporter(
            target="control_api:50051",
            token=TOKEN,
            ca_cert_path="/tmp/ca.pem",
        )


def test_from_settings_disables_reporter_when_cert_is_unreadable():
    settings = ConsumerSettings(
        control_api_grpc_target="control_api:50051",
        agent_report_token=TOKEN,
        control_api_grpc_ca_cert_path="/tmp/does-not-exist-ca.pem",
        control_api_grpc_cert_chain_path="/tmp/does-not-exist.pem",
        control_api_grpc_private_key_path="/tmp/does-not-exist-key.pem",
    )

    assert ViolationReporter.from_settings(settings) is None


class RecordingServicer(linx_agent_pb2_grpc.AgentBridgeServicer):
    def __init__(self):
        self.violations = []
        self.metadata = []

    def ReportViolation(self, request, context):
        self.violations.append(request)
        self.metadata.append(dict(context.invocation_metadata()))
        return linx_agent_pb2.Ack(ok=True)


@pytest.fixture
def grpc_server():
    from concurrent import futures

    servicer = RecordingServicer()
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=2))
    linx_agent_pb2_grpc.add_AgentBridgeServicer_to_server(servicer, server)
    port = server.add_insecure_port("127.0.0.1:0")
    server.start()
    try:
        yield f"127.0.0.1:{port}", servicer
    finally:
        server.stop(0)


def test_report_against_real_grpc_server(grpc_server):
    target, servicer = grpc_server
    reporter = ViolationReporter(
        target=target,
        token=TOKEN,
        timeout=5.0,
        allow_insecure=True,
    )
    violation = make_violation()
    violation_id = build_violation_id(
        app_id=violation.app_id,
        rule_id=violation.rule_id,
        dev_eui=violation.dev_eui,
        timestamp="2026-12-13T12:00:00Z",
        event_type="reading",
    )

    try:
        assert reporter.report(violation, violation_id=violation_id) is True
        assert reporter.report(violation, violation_id=violation_id) is True
    finally:
        reporter.close()

    assert [item.violation_id for item in servicer.violations] == [
        violation_id,
        violation_id,
    ]
    assert servicer.metadata[0]["authorization"] == f"Bearer {TOKEN}"
