import pytest

SERVICE_TOKEN = "client-agent-service-token-0123456789abcdef"


@pytest.fixture
def service_headers() -> dict[str, str]:
    """Headers de serviço exigidos por /health (#84)."""
    return {"X-Service-Token": SERVICE_TOKEN}


@pytest.fixture(autouse=True)
def setup_test_env(monkeypatch: pytest.MonkeyPatch):
    """Garante variáveis de ambiente mínimas durante os testes."""
    monkeypatch.setenv("SAAS_GRPC_HOST", "localhost:50051")
    monkeypatch.setenv("SERVICE_TOKEN", SERVICE_TOKEN)
    # mTLS (#82): não herdar credenciais do ambiente do desenvolvedor/CI.
    for name in (
        "GRPC_CA_CERT_PATH",
        "GRPC_CLIENT_CERT_PATH",
        "GRPC_CLIENT_KEY_PATH",
    ):
        monkeypatch.delenv(name, raising=False)
