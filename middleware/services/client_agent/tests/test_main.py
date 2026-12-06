import pytest
from starlette.testclient import TestClient

from agent.main import app


def test_health_returns_ok_without_external_dependency(
    service_headers: dict[str, str],
) -> None:
    with TestClient(app) as client:
        response = client.get("/health", headers=service_headers)

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_health_requires_service_token() -> None:
    with TestClient(app) as client:
        response = client.get("/health")

    assert response.status_code == 401
    assert response.json() == {"detail": "Invalid service token"}


def test_health_rejects_wrong_service_token() -> None:
    with TestClient(app) as client:
        response = client.get("/health", headers={"X-Service-Token": "wrong"})

    assert response.status_code == 401


@pytest.mark.parametrize(
    "field",
    [
        "saas_grpc_host",
        "grpc_timeout_seconds",
        "config_cache_ttl_seconds",
        "grpc_ca_cert_path",
        "grpc_client_cert_path",
        "grpc_client_key_path",
        "grpc_retry_max_attempts",
        "grpc_retry_base_delay_seconds",
        "grpc_retry_max_delay_seconds",
        "grpc_circuit_breaker_failure_threshold",
        "grpc_circuit_breaker_recovery_seconds",
    ],
)
def test_config_has_no_grpc_fields(field: str) -> None:
    from agent.config import AgentSettings

    assert field not in AgentSettings.model_fields


def test_health_uses_settings_cached_in_lifespan(
    monkeypatch: pytest.MonkeyPatch, service_headers: dict[str, str]
) -> None:
    """`SERVICE_TOKEN` mudando no .env não afeta requests da mesma sessão."""
    with TestClient(app) as client:
        assert (
            client.get("/health", headers=service_headers).status_code == 200
        )

        monkeypatch.setenv("SERVICE_TOKEN", "outro-token")

        assert (
            client.get("/health", headers=service_headers).status_code == 200
        )
