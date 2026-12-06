"""Testes de integração do RPC ReportViolation no control_api (#336).

Servidor gRPC real em 127.0.0.1:0 com banco de teste compartilhado.
"""

from uuid import uuid4

import grpc
import pytest
from linx_shared.grpc import linx_agent_pb2, linx_agent_pb2_grpc
from linx_shared.models.application import Application
from linx_shared.models.tenant import Tenant

from control_api.grpc_server import ControlAgentServicer
from control_api.models import Alert, Rule

VALID_TOKEN = "a" * 32


def _make_rule(db_session) -> Rule:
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
        action_type="telegram",
    )
    db_session.add(rule)
    db_session.commit()
    return rule


@pytest.fixture
def grpc_target(db_session):
    """Sobe o servidor gRPC real e devolve (host:port, servicer, session)."""
    from control_api.grpc_server import create_grpc_server

    servicer = ControlAgentServicer(session_factory=lambda: db_session)
    server = create_grpc_server(
        servicer,
        host="127.0.0.1",
        port=0,
        auth_token=VALID_TOKEN,
    )
    port = server.add_insecure_port("127.0.0.1:0")
    server.start()
    yield f"127.0.0.1:{port}", servicer, db_session
    server.stop(0)


def _violation(
    rule: Rule, message: str = ""
) -> "linx_agent_pb2.Violation":  # type: ignore[name-defined]
    return linx_agent_pb2.Violation(  # type: ignore[attr-defined]
        rule_id=str(rule.id),
        dev_eui="AABBCCDDEEFF0011",
        message=message,
        violation_id=str(uuid4()),
    )


def _stub(target: str) -> linx_agent_pb2_grpc.AgentBridgeStub:
    channel = grpc.insecure_channel(target)
    return linx_agent_pb2_grpc.AgentBridgeStub(channel)


def _metadata(token: str = VALID_TOKEN) -> list[tuple[str, str]]:
    return [("authorization", f"Bearer {token}")]


def test_report_violation_persists_alert(grpc_target):
    target, _servicer, session = grpc_target
    rule = _make_rule(session)

    violation = _violation(rule, message="temperature > 50.0")
    rule_id = rule.id
    ack = _stub(target).ReportViolation(violation, metadata=_metadata())

    assert ack.ok is True
    alert = session.query(Alert).one()
    assert str(alert.id) == violation.violation_id
    assert alert.rule_id == rule_id
    assert alert.dev_eui == "AABBCCDDEEFF0011"
    assert alert.message == "temperature > 50.0"
    assert alert.notified is False
    assert alert.triggered_at.tzinfo is not None


def test_retry_same_violation_id_does_not_duplicate(grpc_target):
    target, _servicer, session = grpc_target
    rule = _make_rule(session)

    violation = _violation(rule, message="temperature > 50.0")
    first = _stub(target).ReportViolation(violation, metadata=_metadata())
    second = _stub(target).ReportViolation(violation, metadata=_metadata())

    assert first.ok is True
    assert second.ok is True
    assert session.query(Alert).count() == 1


def test_unknown_rule_returns_not_ok(grpc_target):
    target, _servicer, session = grpc_target
    _make_rule(session)

    violation = linx_agent_pb2.Violation(
        # type: ignore[attr-defined]
        rule_id=str(uuid4()),
        dev_eui="AABBCCDDEEFF0011",
        message="x",
        violation_id=str(uuid4()),
    )
    ack = _stub(target).ReportViolation(violation, metadata=_metadata())

    assert ack.ok is False
    assert "rule not found" in ack.error


def test_invalid_uuid_returns_not_ok(grpc_target):
    target, _servicer, session = grpc_target
    _make_rule(session)

    violation = linx_agent_pb2.Violation(
        # type: ignore[attr-defined]
        rule_id="not-a-uuid",
        dev_eui="AABBCCDDEEFF0011",
        message="x",
        violation_id=str(uuid4()),
    )
    ack = _stub(target).ReportViolation(violation, metadata=_metadata())

    assert ack.ok is False


def test_empty_dev_eui_returns_not_ok(grpc_target):
    target, _servicer, session = grpc_target
    rule = _make_rule(session)

    violation = linx_agent_pb2.Violation(
        # type: ignore[attr-defined]
        rule_id=str(rule.id),
        dev_eui="",
        message="x",
        violation_id=str(uuid4()),
    )
    ack = _stub(target).ReportViolation(violation, metadata=_metadata())

    assert ack.ok is False


def test_dev_eui_longer_than_16_returns_not_ok(grpc_target):
    target, _servicer, session = grpc_target
    rule = _make_rule(session)

    violation = linx_agent_pb2.Violation(
        # type: ignore[attr-defined]
        rule_id=str(rule.id),
        dev_eui="A" * 17,
        message="x",
        violation_id=str(uuid4()),
    )
    ack = _stub(target).ReportViolation(violation, metadata=_metadata())

    assert ack.ok is False


def test_empty_message_gets_rule_fallback(grpc_target):
    target, _servicer, session = grpc_target
    rule = _make_rule(session)

    ack = _stub(target).ReportViolation(
        _violation(rule, message=""), metadata=_metadata()
    )

    assert ack.ok is True
    alert = session.query(Alert).one()
    assert alert.message == "temperature > 50.0"


def test_missing_token_is_unauthenticated(grpc_target):
    target, _servicer, session = grpc_target
    rule = _make_rule(session)

    with pytest.raises(grpc.RpcError) as excinfo:
        _stub(target).ReportViolation(_violation(rule), metadata=[])

    assert excinfo.value.code() == grpc.StatusCode.UNAUTHENTICATED


def test_wrong_token_is_unauthenticated(grpc_target):
    target, _servicer, session = grpc_target
    rule = _make_rule(session)

    with pytest.raises(grpc.RpcError) as excinfo:
        _stub(target).ReportViolation(
            _violation(rule), metadata=_metadata("b" * 32)
        )

    assert excinfo.value.code() == grpc.StatusCode.UNAUTHENTICATED
    # Sem vazar o valor esperado.
    assert "a" * 32 not in str(excinfo.value)


def test_get_app_config_is_unimplemented(grpc_target):
    target, _servicer, session = grpc_target
    _make_rule(session)

    with pytest.raises(grpc.RpcError) as excinfo:
        _stub(target).GetAppConfig(
            linx_agent_pb2.AppId(  # type: ignore[attr-defined, name-defined]
                app_id=str(uuid4())
            ),
            metadata=_metadata(),
        )

    assert excinfo.value.code() == grpc.StatusCode.UNIMPLEMENTED


def test_sync_rule_is_unimplemented(grpc_target):
    target, _servicer, session = grpc_target
    _make_rule(session)

    with pytest.raises(grpc.RpcError) as excinfo:
        _stub(target).SyncRule(
            linx_agent_pb2.Rule(  # type: ignore[attr-defined, name-defined]
                id=str(uuid4()),
                sensor_field="temperature",
                operator=">",
                threshold=50.0,
                action_type="telegram",
            ),
            metadata=_metadata(),
        )

    assert excinfo.value.code() == grpc.StatusCode.UNIMPLEMENTED


def test_database_error_is_unavailable(grpc_target, monkeypatch):
    target, _servicer, session = grpc_target
    rule = _make_rule(session)

    from sqlalchemy.exc import SQLAlchemyError

    def broken_factory():
        raise SQLAlchemyError("boom")

    _servicer._session_factory = broken_factory

    with pytest.raises(grpc.RpcError) as excinfo:
        _stub(target).ReportViolation(_violation(rule), metadata=_metadata())

    assert excinfo.value.code() == grpc.StatusCode.UNAVAILABLE
    assert "boom" not in str(excinfo.value)


def test_integrity_error_on_commit_is_treated_as_dedup(db_session):
    """Race de retry: dois servicers passam o check e o segundo commit falha
    com IntegrityError — deve retornar Ack(ok=True), não UNAVAILABLE."""
    from sqlalchemy.exc import IntegrityError

    rule = _make_rule(db_session)
    violation = _violation(rule, message="x")

    class _FakeAbort(Exception):
        pass

    class FakeContext:
        def __init__(self):
            self.code = None
            self.detail = ""

        def abort(self, code, detail):
            self.code = code
            self.detail = detail
            raise _FakeAbort()

        def invocation_metadata(self):
            return _metadata()

    servicer = ControlAgentServicer(session_factory=lambda: db_session)
    servicer._expected_token = VALID_TOKEN
    original_commit = db_session.commit
    state = {"first": True}

    def broken_commit():
        if state["first"]:
            state["first"] = False
            # Outro worker persistiu a mesma PK: o INSERT deles "venceu" e o
            # nosso commit cai no IntegrityError após o deles chegar.
            original_commit()
            raise IntegrityError("dup", None, None)
        raise IntegrityError("dup", None, None)

    db_session.commit = broken_commit

    ack = servicer.ReportViolation(violation, FakeContext())

    db_session.commit = original_commit
    assert ack.ok is True


def test_integrity_error_from_fk_is_unavailable_not_ok(db_session):
    """FK violation (rule apagada entre SELECT e INSERT) não vira dedup."""
    from sqlalchemy.exc import IntegrityError

    rule = _make_rule(db_session)
    violation = _violation(rule, message="x")

    class _FakeAbort(Exception):
        pass

    class FakeContext:
        def __init__(self):
            self.code = None
            self.detail = ""

        def abort(self, code, detail):
            self.code = code
            self.detail = detail
            raise _FakeAbort()

        def invocation_metadata(self):
            return _metadata()

    servicer = ControlAgentServicer(session_factory=lambda: db_session)
    servicer._expected_token = VALID_TOKEN
    original_commit = db_session.commit

    def broken_commit():
        raise IntegrityError("fk", None, None)

    db_session.commit = broken_commit
    context = FakeContext()
    with pytest.raises(_FakeAbort):
        servicer.ReportViolation(violation, context)
    db_session.commit = original_commit
    assert context.code == grpc.StatusCode.UNAVAILABLE
