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
os.environ.setdefault("EDGE_SERVICE_TOKEN", "test-edge-token")
os.environ.setdefault("STREAM_TICKET_SECRET", "test-stream-ticket-secret")
os.environ.setdefault("CONTROL_API_URL", "http://control_api.test")
