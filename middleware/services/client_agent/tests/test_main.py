from unittest.mock import patch

import pytest
from starlette.testclient import TestClient

from agent.main import app


def test_health_reports_saas_connectivity(
    service_headers: dict[str, str],
) -> None:
    with patch("agent.main.SaasGrpcClient") as client_cls:
        client_cls.return_value.check_connectivity.return_value = True
        with TestClient(app) as client:
            assert client.get("/health", headers=service_headers).json() == {
                "status": "ok",
                "saas_grpc": True,
            }


def test_health_degraded_when_saas_unreachable(
    service_headers: dict[str, str],
) -> None:
    with patch("agent.main.SaasGrpcClient") as client_cls:
        client_cls.return_value.check_connectivity.return_value = False
        with TestClient(app) as client:
            response = client.get("/health", headers=service_headers)

    assert response.status_code == 503
    assert response.json() == {"status": "degraded", "saas_grpc": False}


def test_health_rechecks_connectivity_after_ttl(
    service_headers: dict[str, str],
) -> None:
    with patch("agent.main.SaasGrpcClient") as client_cls:
        instance = client_cls.return_value
        instance.check_connectivity.return_value = True
        with TestClient(app) as client:
            assert (
                client.get("/health", headers=service_headers).json()[
                    "saas_grpc"
                ]
                is True
            )

            instance.check_connectivity.return_value = False
            app.state.saas_checked_at = 0.0

            response = client.get("/health", headers=service_headers)

    assert response.status_code == 503
    assert response.json() == {"status": "degraded", "saas_grpc": False}


def test_health_requires_service_token() -> None:
    with patch("agent.main.SaasGrpcClient") as client_cls:
        client_cls.return_value.check_connectivity.return_value = True
        with TestClient(app) as client:
            response = client.get("/health")

    assert response.status_code == 401
    assert response.json() == {"detail": "Invalid service token"}


def test_health_rejects_wrong_service_token() -> None:
    with patch("agent.main.SaasGrpcClient") as client_cls:
        client_cls.return_value.check_connectivity.return_value = True
        with TestClient(app) as client:
            response = client.get(
                "/health", headers={"X-Service-Token": "wrong-token"}
            )

    assert response.status_code == 401


def test_health_does_not_reread_service_token_per_request(
    monkeypatch: pytest.MonkeyPatch, service_headers: dict[str, str]
) -> None:
    with patch("agent.main.SaasGrpcClient") as client_cls:
        client_cls.return_value.check_connectivity.return_value = True
        with TestClient(app) as client:
            monkeypatch.setenv("SERVICE_TOKEN", "rotated-token")

            assert (
                client.get("/health", headers=service_headers).status_code
                == 200
            )
            assert (
                client.get(
                    "/health", headers={"X-Service-Token": "rotated-token"}
                ).status_code
                == 401
            )


def test_health_fails_closed_when_service_token_is_not_configured(
    monkeypatch: pytest.MonkeyPatch, service_headers: dict[str, str]
) -> None:
    monkeypatch.delenv("SERVICE_TOKEN", raising=False)

    with patch("agent.main.SaasGrpcClient") as client_cls:
        client_cls.return_value.check_connectivity.return_value = True
        with TestClient(app) as client:
            response = client.get("/health", headers=service_headers)

    assert response.status_code == 503
    assert response.json() == {"detail": "Service unavailable"}


def test_lifespan_registers_and_closes_client() -> None:
    with patch("agent.main.SaasGrpcClient") as client_cls:
        instance = client_cls.return_value
        instance.check_connectivity.return_value = False
        with TestClient(app):
            assert app.state.saas_client is instance
            assert app.state.saas_connected is False
        instance.close.assert_called_once()


def test_lifespan_forwards_mtls_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GRPC_CA_CERT_PATH", "/certs/ca.crt")
    monkeypatch.setenv("GRPC_CLIENT_CERT_PATH", "/certs/client.crt")
    monkeypatch.setenv("GRPC_CLIENT_KEY_PATH", "/certs/client.key")

    with patch("agent.main.SaasGrpcClient") as client_cls:
        client_cls.return_value.check_connectivity.return_value = False
        with TestClient(app):
            pass

    client_cls.assert_called_once()
    kwargs = client_cls.call_args.kwargs
    assert kwargs["ca_cert_path"] == "/certs/ca.crt"
    assert kwargs["client_cert_path"] == "/certs/client.crt"
    assert kwargs["client_key_path"] == "/certs/client.key"
