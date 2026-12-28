"""Fixtures e variáveis de ambiente do telemetry_edge do tenant."""

from __future__ import annotations

import os

os.environ.setdefault("APP_ID", "app-a")
os.environ.setdefault(
    "RABBIT_URL", "amqp://tenant:ci-rabbit-pass@localhost:5672/%2f"
)
os.environ.setdefault("EXT_REDIS_URL", "redis://localhost:6379/0")
os.environ.setdefault("DB_HOST", "timescaledb")
os.environ.setdefault("DB_PORT", "5432")
os.environ.setdefault("DB_USER", "tenant")
os.environ.setdefault("DB_PASSWORD", "ci-tenant-db-pass")
os.environ.setdefault("DB_NAME", "tenantdb")
from tests.tokens import token_for  # noqa: E402

os.environ.setdefault("APP_SERVICE_TOKEN", token_for("app-a"))
os.environ.setdefault("STREAM_TICKET_SECRET", "test-stream-ticket-secret")
os.environ.setdefault("CONTROL_API_URL", "http://control_api.test")
# Fallback local de criptografia é permitido apenas em dev/test (explícito).
os.environ.setdefault("WEBHOOK_SECRET_ALLOW_LOCAL_FALLBACK", "true")
os.environ.setdefault(
    "LINX_ENCRYPTION_KEY",
    "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
)
