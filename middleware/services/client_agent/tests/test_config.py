from pathlib import Path

import pytest

from agent.config import AgentSettings


def test_settings_have_no_app_id():
    settings = AgentSettings()
    assert not hasattr(settings, "app_id")


def test_settings_defaults(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.delenv("SAAS_GRPC_HOST", raising=False)
    monkeypatch.delenv("SERVICE_TOKEN", raising=False)
    monkeypatch.chdir(tmp_path)

    settings = AgentSettings()

    assert settings.saas_grpc_host == "agent_bridge:50051"
    assert settings.grpc_timeout_seconds == 5.0
    assert settings.config_cache_ttl_seconds == 60.0
    assert settings.grpc_ca_cert_path == ""
    assert settings.grpc_client_cert_path == ""
    assert settings.grpc_client_key_path == ""
    assert settings.jwt_public_key == ""
    assert settings.service_token == ""
    assert settings.grpc_retry_max_attempts == 3
    assert settings.grpc_retry_base_delay_seconds == 0.5
    assert settings.grpc_retry_max_delay_seconds == 8.0
    assert settings.grpc_circuit_breaker_failure_threshold == 5
    assert settings.grpc_circuit_breaker_recovery_seconds == 30.0


def test_settings_read_mtls_paths_from_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GRPC_CA_CERT_PATH", "/certs/ca.crt")
    monkeypatch.setenv("GRPC_CLIENT_CERT_PATH", "/certs/client.crt")
    monkeypatch.setenv("GRPC_CLIENT_KEY_PATH", "/certs/client.key")

    settings = AgentSettings()

    assert settings.grpc_ca_cert_path == "/certs/ca.crt"
    assert settings.grpc_client_cert_path == "/certs/client.crt"
    assert settings.grpc_client_key_path == "/certs/client.key"


def test_settings_read_service_token_from_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SERVICE_TOKEN", "shared-service-token")

    settings = AgentSettings()

    assert settings.service_token == "shared-service-token"
