"""Configuração do integration-edge (#367).

O edge não fala com banco nem com o broker: só conhece as URLs internas dos
backends, o token de serviço que o identifica e o Redis dedicado ao cache de
credenciais e ao rate limit.
"""

from __future__ import annotations

from pathlib import Path

from linx_shared.core.config import Settings as SharedSettings
from linx_shared.core.config import require_secret
from pydantic import Field, model_validator
from pydantic_settings import SettingsConfigDict

# Arquivo .env único na raiz de linx_core (mesmo padrão dos demais serviços).
_ENV_FILE = Path(__file__).resolve().parents[4] / ".env"


class Settings(SharedSettings):
    model_config = SettingsConfigDict(
        env_file=_ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    control_api_url: str = "http://control_api:8000"
    # Fallback explícito para testes/ferramentas locais. Em produção a URL do
    # telemetry_edge é resolvida por aplicação no control_api
    # (/internal/v1/applications/{app_id}/telemetry-edge-url).
    telemetry_edge_url_fallback: str = ""
    edge_service_token: str = Field(default="", repr=False)
    app_service_token_pepper: str = Field(default="", repr=False)
    ext_redis_url: str = "redis://redis:6379/2"
    ext_cache_ttl_seconds: int = 30
    ext_api_rate_limit_default: str = "60/minute"
    ext_rate_limit_fail_open: bool = False
    upstream_timeout_seconds: float = 30.0
    audit_worker_enabled: bool = True
    audit_batch_size: int = 50
    audit_flush_interval_seconds: float = 1.0
    audit_max_queue: int = 1000

    @model_validator(mode="after")
    def _validate_service_secrets(self) -> "Settings":
        self.edge_service_token = require_secret(
            "EDGE_SERVICE_TOKEN", self.edge_service_token
        )
        self.app_service_token_pepper = require_secret(
            "APP_SERVICE_TOKEN_PEPPER", self.app_service_token_pepper
        )
        return self


settings = Settings()
