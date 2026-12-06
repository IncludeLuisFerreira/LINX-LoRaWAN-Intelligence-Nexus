import pytest

SERVICE_TOKEN = "client-agent-service-token-0123456789abcdef"


@pytest.fixture
def service_headers() -> dict[str, str]:
    """Headers de serviço exigidos por /health (#84)."""
    return {"X-Service-Token": SERVICE_TOKEN}


@pytest.fixture(autouse=True)
def setup_test_env(monkeypatch: pytest.MonkeyPatch):
    """Garante variáveis de ambiente mínimas durante os testes."""
    monkeypatch.setenv("SERVICE_TOKEN", SERVICE_TOKEN)
