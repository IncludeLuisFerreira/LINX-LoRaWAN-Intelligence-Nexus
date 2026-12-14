"""Configuração do telemetry-edge (#367).

O serviço fala com três dependências: RabbitMQ central (stream agregado),
TimescaleDB central (store) e Redis dedicado ao fan-out. Nenhuma delas usa o
banco por-aplicação nem os containers DinD.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from linx_shared.core.config import Settings as SharedSettings
from linx_shared.core.config import require_connection_string
from linx_shared.messaging.events import CANONICAL_EXCHANGE
from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import SettingsConfigDict

# Arquivo .env único na raiz de linx_core (mesmo padrão dos demais serviços).
_ENV_FILE = Path(__file__).resolve().parents[4] / ".env"


class Settings(SharedSettings):
    model_config = SettingsConfigDict(
        env_file=_ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    rabbit_url: str = Field(default="", repr=False)
    rabbit_exchange_prefix: str = "linx.telemetry"
    central_queue_name: str = "linx.telemetry.central"
    # Lista CSV de exchanges conhecidos para ligar a fila central com ``#``.
    # Vazia = confiar nas declarações do middleware, que liga a fila central
    # a cada exchange de app no momento em que o exchange é criado.
    central_exchanges: str = ""
    # Ingestão canônica (#376/#401): exchange único com eventos normalizados
    # em ``tenant.{app_id}.canonical``. O binding é fixo e não depende de
    # ``CENTRAL_EXCHANGES``.
    canonical_exchange: str = CANONICAL_EXCHANGE
    canonical_binding_key: str = "tenant.*.canonical"
    rabbit_prefetch_count: int = 50
    rabbit_connect_max_attempts: int = 5
    rabbit_connect_backoff_seconds: float = 1.0
    consumer_handler_timeout_seconds: float = 30.0

    store_url: str = Field(
        default="",
        repr=False,
        validation_alias=AliasChoices(
            "TELEMETRY_STORE_URL", "STORE_URL", "store_url"
        ),
    )
    store_schema: str = "public"
    store_min_size: int = 1
    store_max_size: int = 10

    ext_redis_url: str = "redis://localhost:6379/0"
    # Webhooks (H1/H2): config/entregas vivem no Postgres principal do
    # identity_api, não no TimescaleDB do store de telemetria.
    webhook_db_url: str = Field(
        default="",
        repr=False,
        validation_alias=AliasChoices("WEBHOOK_DB_URL", "webhook_db_url"),
    )
    webhook_http_timeout_seconds: float = 10.0
    webhook_worker_poll_seconds: float = 1.0
    webhook_worker_batch_size: int = 50
    # Executor de retries (gap do slice H): payload pendente em Redis.
    webhook_retry_poll_seconds: float = 1.0
    webhook_retry_batch_size: int = 50

    # Stream/histórico (slice I). O token do edge revalida a identidade já
    # autenticada pelo integration-edge; o ticket efêmero permite que o
    # browser (EventSource não envia header) abra o SSE sem expor a API key.
    # Exportação opcional para boards externos (ThingsBoard etc.).
    # URL vazia desliga o exporter.
    telemetry_export_url: str = ""
    telemetry_export_format: Literal["generic", "thingsboard"] = "generic"
    telemetry_export_headers: str = "{}"
    telemetry_export_device_tokens: str = "{}"
    telemetry_export_timeout_seconds: float = 5.0
    telemetry_export_retry_attempts: int = 3
    telemetry_export_retry_backoff_seconds: float = 1.0
    telemetry_export_queue_size: int = 1000

    edge_service_token: str = Field(default="", repr=False)
    control_api_url: str = "http://control_api:8000"
    stream_ticket_secret: str = Field(default="", repr=False)
    stream_ticket_ttl_seconds: int = 60
    stream_heartbeat_seconds: float = 20.0
    stream_resume_limit: int = 50

    http_host: str = "0.0.0.0"
    http_port: int = 8000

    @field_validator("rabbit_url")
    @classmethod
    def _validate_rabbit_url(cls, value: str) -> str:
        return require_connection_string("RABBIT_URL", value, ("guest:guest",))

    @field_validator("store_url")
    @classmethod
    def _validate_store_url(cls, value: str) -> str:
        return require_connection_string("TELEMETRY_STORE_URL", value)

    @field_validator("webhook_db_url")
    @classmethod
    def _validate_webhook_db_url(cls, value: str) -> str:
        return require_connection_string("WEBHOOK_DB_URL", value)

    @field_validator(
        "telemetry_export_headers",
        "telemetry_export_device_tokens",
    )
    @classmethod
    def _validate_export_json(cls, value: str) -> str:
        try:
            parsed = json.loads(value or "{}")
        except (TypeError, ValueError) as exc:
            raise ValueError("export config must be a JSON object") from exc
        if not isinstance(parsed, dict):
            raise ValueError("export config must be a JSON object")
        return value

    @property
    def exchange_list(self) -> list[str]:
        return [
            name.strip()
            for name in self.central_exchanges.split(",")
            if name.strip()
        ]

    @property
    def app_exchange_prefix(self) -> str:
        return f"{self.rabbit_exchange_prefix}."


settings = Settings()
