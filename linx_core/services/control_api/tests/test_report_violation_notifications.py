"""Wiring de notificações no RPC ReportViolation (#92)."""

from uuid import uuid4

from linx_shared.grpc import linx_agent_pb2
from linx_shared.models.application import Application
from linx_shared.models.tenant import Tenant

from control_api.grpc_server import ControlAgentServicer, create_grpc_server
from control_api.models import Alert, Rule

VALID_TOKEN = "a" * 32


class FakeNotifier:
    def __init__(self, delivered=True, error=None):
        self.delivered = delivered
        self.error = error
        self.calls = []

    def notify_application(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return self.delivered


def _make_rule(db_session, action_type="telegram"):
    tenant = Tenant(id=uuid4(), name="ACME")
    application = Application(id=uuid4(), tenant_id=tenant.id, name="Fábrica")
    db_session.add_all([tenant, application])
    db_session.flush()

    rule = Rule(
        tenant_id=tenant.id,
        application_id=application.id,
        sensor_field="temperature",
        operator=">",
        threshold=50.0,
        action_type=action_type,
    )
    db_session.add(rule)
    db_session.commit()
    return rule


def _violation(rule, message=""):
    return linx_agent_pb2.Violation(  # type: ignore[attr-defined]
        rule_id=str(rule.id),
        dev_eui="AABBCCDDEEFF0011",
        message=message,
        violation_id=str(uuid4()),
    )


def _metadata():
    return [("authorization", f"Bearer {VALID_TOKEN}")]


def _stub(target):
    import grpc
    from linx_shared.grpc import linx_agent_pb2_grpc

    return linx_agent_pb2_grpc.AgentBridgeStub(grpc.insecure_channel(target))


def _start_server(db_session, notifier):
    servicer = ControlAgentServicer(
        session_factory=lambda: db_session, notifier=notifier
    )
    server = create_grpc_server(
        servicer,
        host="127.0.0.1",
        port=0,
        auth_token=VALID_TOKEN,
    )
    port = server.add_insecure_port("127.0.0.1:0")
    server.start()
    return server, f"127.0.0.1:{port}"


def test_report_violation_notifies_and_marks_alert(db_session):
    rule = _make_rule(db_session)
    application_id = str(rule.application_id)
    notifier = FakeNotifier(delivered=True)
    server, target = _start_server(db_session, notifier)
    try:
        ack = _stub(target).ReportViolation(
            _violation(rule), metadata=_metadata()
        )
    finally:
        server.stop(0)

    alert = db_session.query(Alert).one()
    assert ack.ok is True
    assert alert.notified is True
    assert notifier.calls[0]["action_type"] == "telegram"
    assert notifier.calls[0]["application_id"] == application_id
    assert notifier.calls[0]["alert_id"] == str(alert.id)


def test_downlink_rule_does_not_notify(db_session):
    rule = _make_rule(db_session, action_type="downlink")
    notifier = FakeNotifier()
    server, target = _start_server(db_session, notifier)
    try:
        ack = _stub(target).ReportViolation(
            _violation(rule), metadata=_metadata()
        )
    finally:
        server.stop(0)

    assert ack.ok is True
    assert notifier.calls == []


def test_notification_failure_does_not_break_rpc(db_session):
    rule = _make_rule(db_session)
    notifier = FakeNotifier(error=RuntimeError("boom"))
    server, target = _start_server(db_session, notifier)
    try:
        ack = _stub(target).ReportViolation(
            _violation(rule), metadata=_metadata()
        )
    finally:
        server.stop(0)

    assert ack.ok is True
    assert db_session.query(Alert).one().notified is False


def test_already_notified_alert_is_not_resent(db_session):
    rule = _make_rule(db_session)
    notifier = FakeNotifier(delivered=True)
    server, target = _start_server(db_session, notifier)
    try:
        violation = _violation(rule)
        _stub(target).ReportViolation(violation, metadata=_metadata())
        _stub(target).ReportViolation(violation, metadata=_metadata())
    finally:
        server.stop(0)

    assert len(notifier.calls) == 1


def test_pending_notification_is_retried_on_duplicate(db_session):
    rule = _make_rule(db_session)
    notifier = FakeNotifier(delivered=True)
    server, target = _start_server(db_session, notifier)
    try:
        violation = _violation(rule)
        _stub(target).ReportViolation(violation, metadata=_metadata())
        alert = db_session.query(Alert).one()
        alert.notified = False
        db_session.commit()

        _stub(target).ReportViolation(violation, metadata=_metadata())
    finally:
        server.stop(0)

    assert len(notifier.calls) == 2
    assert db_session.query(Alert).one().notified is True
