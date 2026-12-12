import os

# O edge não deve tentar falar com backends reais durante os testes.
os.environ.setdefault("EXT_REDIS_URL", "redis://localhost:55439/5")
os.environ.setdefault("CONTROL_API_URL", "http://control-api.test")
os.environ.setdefault("TELEMETRY_EDGE_URL", "http://telemetry-edge.test")
os.environ.setdefault(
    "EDGE_SERVICE_TOKEN", "test-edge-service-token-0123456789abcdef"
)
os.environ.setdefault("AUDIT_WORKER_ENABLED", "false")
