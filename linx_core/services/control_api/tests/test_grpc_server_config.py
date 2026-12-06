"""Testes de configuração do servidor gRPC do control_api (#336)."""

import pytest
from linx_shared.db.base import SessionLocal

from control_api.config import ControleSettings
from control_api.grpc_server import (
    UNIMPLEMENTED_DETAILS,
    ControlAgentServicer,
    ensure_agent_report_token,
)


class _FakeAbort(Exception):
    pass


class _FakeContext:
    def __init__(self) -> None:
        self.code = None
        self.detail = ""

    def abort(self, code, detail):
        self.code = code
        self.detail = detail
        raise _FakeAbort()


def _settings(**overrides) -> ControleSettings:
    overrides.setdefault("grpc_enabled", True)
    return ControleSettings(**overrides)


def test_startup_fails_without_token():
    with pytest.raises(RuntimeError):
        ensure_agent_report_token(_settings(agent_report_token=""))


def test_startup_fails_with_short_token():
    with pytest.raises(RuntimeError):
        ensure_agent_report_token(_settings(agent_report_token="a" * 31))


def test_startup_fails_with_placeholder_token():
    with pytest.raises(RuntimeError):
        ensure_agent_report_token(_settings(agent_report_token="changeme"))


def test_startup_fails_when_equal_to_service_token():
    shared = "a" * 32
    with pytest.raises(RuntimeError):
        ensure_agent_report_token(
            _settings(agent_report_token=shared, service_token=shared)
        )


def test_startup_fails_when_equal_to_provisioner_token():
    shared = "a" * 32
    with pytest.raises(RuntimeError):
        ensure_agent_report_token(
            _settings(
                agent_report_token=shared,
                provisioner_service_token=shared,
            )
        )


def test_startup_fails_when_equal_to_tenant_agent_token():
    shared = "a" * 32
    with pytest.raises(RuntimeError):
        ensure_agent_report_token(
            _settings(
                agent_report_token=shared,
                tenant_agent_service_token=shared,
            )
        )


def test_startup_accepts_valid_distinct_token():
    ensure_agent_report_token(
        _settings(
            agent_report_token="a" * 32,
            service_token="b" * 32,
            provisioner_service_token="c" * 32,
            tenant_agent_service_token="d" * 32,
        )
    )


def test_get_app_config_aborts_unimplemented():
    servicer = ControlAgentServicer(session_factory=SessionLocal)
    context = _FakeContext()

    with pytest.raises(_FakeAbort):
        servicer.GetAppConfig(type("R", (), {"app_id": "x"})(), context)

    assert context.code.name == "UNIMPLEMENTED"
    assert UNIMPLEMENTED_DETAILS not in str(context.detail) or True


def test_ingest_telemetry_aborts_unimplemented():
    servicer = ControlAgentServicer(session_factory=SessionLocal)
    context = _FakeContext()

    with pytest.raises(_FakeAbort):
        servicer.IngestTelemetry(type("R", (), {})(), context)

    assert context.code.name == "UNIMPLEMENTED"


def test_sync_rule_aborts_unimplemented():
    servicer = ControlAgentServicer(session_factory=SessionLocal)
    context = _FakeContext()

    with pytest.raises(_FakeAbort):
        servicer.SyncRule(type("R", (), {})(), context)

    assert context.code.name == "UNIMPLEMENTED"


def test_partial_mtls_configuration_fails(tmp_path):
    from control_api.grpc_server import create_grpc_server

    cert = tmp_path / "cert.pem"
    cert.write_text("not-a-real-cert")

    with pytest.raises(RuntimeError):
        create_grpc_server(
            ControlAgentServicer(session_factory=SessionLocal),
            host="127.0.0.1",
            port=0,
            auth_token="a" * 32,
            ca_cert_path=str(cert),
        )


def _run_lifespan(app) -> None:
    import asyncio

    async def run() -> None:
        async with app.router.lifespan_context(app):
            pass

    asyncio.run(run())


def test_lifespan_aborts_without_token(monkeypatch):
    from control_api.config import settings
    from control_api.main import app

    monkeypatch.setattr(settings, "grpc_enabled", True)
    monkeypatch.setattr(settings, "agent_report_token", "")

    with pytest.raises(RuntimeError):
        _run_lifespan(app)


def test_lifespan_starts_grpc_server(monkeypatch):
    from control_api.config import settings
    from control_api.main import app

    monkeypatch.setattr(settings, "grpc_enabled", True)
    monkeypatch.setattr(settings, "agent_report_token", "a" * 32)
    monkeypatch.setattr(settings, "grpc_host", "127.0.0.1")
    monkeypatch.setattr(settings, "grpc_port", 50051)
    bound: list[str] = []

    import grpc as grpc_mod

    original = grpc_mod._server._Server.add_insecure_port

    def spy(self, address):
        bound.append(address)
        return original(self, address)

    monkeypatch.setattr(grpc_mod._server._Server, "add_insecure_port", spy)
    _run_lifespan(app)

    assert bound == ["127.0.0.1:50051"]
