"""Fixtures comuns e variáveis de ambiente do telemetry-edge."""

from __future__ import annotations

import os

os.environ.setdefault(
    "RABBIT_URL", "amqp://telemetry:telemetry@localhost:5672/"
)
os.environ.setdefault(
    "TELEMETRY_STORE_URL",
    "postgresql://tenant:tenantpass@localhost:55442/telemetry",
)
os.environ.setdefault("EXT_REDIS_URL", "redis://localhost:55439/7")
os.environ.setdefault(
    "WEBHOOK_DB_URL",
    "postgresql+psycopg://linx:ci-db-pass@localhost:55440/linx",
)
# Slice I: autenticação do stream (edge/bearer/ticket).
os.environ.setdefault("EDGE_SERVICE_TOKEN", "test-edge-token")
os.environ.setdefault("STREAM_TICKET_SECRET", "test-stream-ticket-secret")
os.environ.setdefault("CONTROL_API_URL", "http://control_api.test")
