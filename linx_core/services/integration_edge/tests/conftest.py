import os

# O edge não deve tentar falar com backends reais durante os testes.
os.environ.setdefault("EXT_REDIS_URL", "redis://localhost:55439/5")
os.environ.setdefault("CONTROL_API_URL", "http://control-api.test")
os.environ.setdefault(
    "TELEMETRY_EDGE_URL_FALLBACK", "http://telemetry-edge.test"
)
os.environ.setdefault(
    "EDGE_SERVICE_TOKEN", "test-edge-service-token-0123456789abcdef"
)
os.environ.setdefault(
    "APP_SERVICE_TOKEN_PEPPER", "test-app-token-pepper-0123456789abcdef"
)
os.environ.setdefault("AUDIT_WORKER_ENABLED", "false")

import pytest  # noqa: E402


@pytest.fixture
def redis_client():
    """Redis isolado dos testes (DB 5) sempre limpo antes/depois."""
    from integration_edge.redis_client import get_redis

    client = get_redis()
    client.flushdb()
    yield client
    client.flushdb()


@pytest.fixture(autouse=True)
def _clear_audit_queue():
    from integration_edge.audit import audit_queue

    audit_queue.clear()
    yield
    audit_queue.clear()
