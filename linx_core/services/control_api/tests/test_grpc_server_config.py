"""Testes de configuração do servidor gRPC do control_api (#336)."""

import pytest
from linx_shared.app_service_token import derive_app_service_token
from linx_shared.db.base import SessionLocal

from control_api.config import ControleSettings
from control_api.grpc_server import (
    UNIMPLEMENTED_DETAILS,
    ControlAgentServicer,
    ensure_agent_report_token,
    validate_app_service_token,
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


def test_settings_require_chirpstack_token():
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match="CHIRPSTACK_API_TOKEN"):
        ControleSettings(chirpstack_api_token="")


def test_settings_require_app_key_encryption_key():
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match="APP_KEY_ENCRYPTION_KEY"):
        ControleSettings(app_key_encryption_key="")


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


def test_startup_fails_when_equal_to_app_service_token_pepper():
    shared = "a" * 32
    with pytest.raises(RuntimeError):
        ensure_agent_report_token(
            _settings(
                agent_report_token=shared,
                app_service_token_pepper=shared,
            )
        )


def test_startup_normalizes_whitespace_before_comparing_tokens():
    shared = "a" * 32
    with pytest.raises(RuntimeError):
        ensure_agent_report_token(
            _settings(
                agent_report_token=f"  {shared}\n",
                app_service_token_pepper=shared,
            )
        )


def test_startup_accepts_valid_distinct_token():
    ensure_agent_report_token(
        _settings(
            agent_report_token="a" * 32,
            service_token="b" * 32,
            provisioner_service_token="c" * 32,
            tenant_agent_service_token="d" * 32,
            app_service_token_pepper="e" * 32,
        )
    )


def test_get_app_config_aborts_unimplemented():
    servicer = ControlAgentServicer(session_factory=SessionLocal)
    context = _FakeContext()

    with pytest.raises(_FakeAbort):
        servicer.GetAppConfig(type("R", (), {"app_id": "x"})(), context)

    assert context.code.name == "UNIMPLEMENTED"
    assert context.detail == UNIMPLEMENTED_DETAILS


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
    monkeypatch.setattr(settings, "grpc_port", 0)
    bound: list[str] = []

    import grpc as grpc_mod

    original = grpc_mod._server._Server.add_insecure_port

    def spy(self, address):
        bound.append(address)
        return original(self, address)

    monkeypatch.setattr(grpc_mod._server._Server, "add_insecure_port", spy)
    _run_lifespan(app)

    assert len(bound) == 1 and bound[0].startswith("127.0.0.1:")


def test_lifespan_fails_when_grpc_port_taken(monkeypatch):
    """Bind falhado (porta ocupada) não deve iniciar "silenciosamente"."""
    import asyncio
    import socket

    from control_api.config import settings
    from control_api.main import app

    occupant = socket.socket()
    occupant.bind(("127.0.0.1", 0))
    occupant.listen(1)
    free_port = occupant.getsockname()[1]

    monkeypatch.setattr(settings, "grpc_enabled", True)
    monkeypatch.setattr(settings, "agent_report_token", "a" * 32)
    monkeypatch.setattr(settings, "grpc_host", "127.0.0.1")
    monkeypatch.setattr(settings, "grpc_port", free_port)

    async def run() -> None:
        async with app.router.lifespan_context(app):
            pass

    try:
        with pytest.raises(RuntimeError):
            asyncio.run(run())
    finally:
        occupant.close()


def test_lifespan_warns_when_running_without_tls(monkeypatch, caplog):
    from control_api.config import settings
    from control_api.main import app

    monkeypatch.setattr(settings, "environment", "development")
    monkeypatch.setattr(settings, "grpc_enabled", True)
    monkeypatch.setattr(settings, "agent_report_token", "a" * 32)
    monkeypatch.setattr(settings, "grpc_host", "127.0.0.1")
    monkeypatch.setattr(settings, "grpc_port", 0)
    monkeypatch.setattr(settings, "grpc_ca_cert_path", "")
    monkeypatch.setattr(settings, "grpc_cert_chain_path", "")
    monkeypatch.setattr(settings, "grpc_private_key_path", "")

    with caplog.at_level("WARNING", logger="control_api.main"):
        _run_lifespan(app)

    assert "sem mTLS" in caplog.text


def test_lifespan_production_requires_tls(monkeypatch):
    from control_api.config import settings
    from control_api.main import app

    monkeypatch.setattr(settings, "environment", "production")
    monkeypatch.setattr(settings, "grpc_enabled", True)
    monkeypatch.setattr(settings, "agent_report_token", "a" * 32)
    monkeypatch.setattr(settings, "grpc_host", "127.0.0.1")
    monkeypatch.setattr(settings, "grpc_port", 0)
    monkeypatch.setattr(settings, "grpc_ca_cert_path", "")
    monkeypatch.setattr(settings, "grpc_cert_chain_path", "")
    monkeypatch.setattr(settings, "grpc_private_key_path", "")

    with pytest.raises(RuntimeError, match="mTLS"):
        _run_lifespan(app)


def test_servicer_accepts_token_with_surrounding_whitespace(monkeypatch):
    """Token com espaços/quebra no env passa no startup e no RPC."""
    from linx_shared.db.base import SessionLocal

    from control_api.config import settings

    monkeypatch.setattr(settings, "agent_report_token", "  " + "a" * 32 + "\n")
    servicer = ControlAgentServicer(session_factory=SessionLocal)

    class FakeContext:
        def __init__(self):
            self.aborted = False

        def abort(self, code, detail):
            self.aborted = True
            raise _FakeAbort()

        def invocation_metadata(self):
            return [("authorization", f"Bearer {'a' * 32}")]

    context = FakeContext()
    ack = servicer.ReportViolation(
        type(
            "R",
            (),
            {
                "rule_id": "x",
                "dev_eui": "y",
                "message": "z",
                "violation_id": "w",
            },
        )(),
        context,
    )

    # Não foi UNAUTHENTICATED (falhou depois, no UUID inválido).
    assert not context.aborted
    assert ack.ok is False


APP_A = "3d7f1a8e-3f4b-4f0a-9b7c-2e1d9a8b7c6d"
APP_B = "8a2b4c6d-1e3f-4a5b-8c7d-9e0f1a2b3c4d"
APP_PEPPER = "control-app-pepper-0123456789abcdef"


def test_validate_app_service_token_accepts_own_app(monkeypatch):
    from control_api.config import settings

    monkeypatch.setattr(settings, "app_service_token_pepper", APP_PEPPER)
    token_a = derive_app_service_token(APP_A, APP_PEPPER)

    assert validate_app_service_token(APP_A, token_a) is True


def test_validate_app_service_token_rejects_other_app(monkeypatch):
    from control_api.config import settings

    monkeypatch.setattr(settings, "app_service_token_pepper", APP_PEPPER)
    token_b = derive_app_service_token(APP_B, APP_PEPPER)

    assert validate_app_service_token(APP_A, token_b) is False


def test_validate_app_service_token_rejects_when_pepper_missing(monkeypatch):
    from control_api.config import settings

    monkeypatch.setattr(settings, "app_service_token_pepper", "")
    token_a = derive_app_service_token(APP_A, APP_PEPPER)

    assert validate_app_service_token(APP_A, token_a) is False
