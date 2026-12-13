from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_PLACEHOLDER_SECRETS = frozenset(
    {
        "changeme",
        "change-me",
        "change-me-in-production",
        "replace-me",
        "replace_me",
        "password",
        "secret",
        "todo",
    }
)


def _require_secret(env_var: str, value: str | None) -> str:
    cleaned = (value or "").strip()
    if not cleaned:
        raise ValueError(
            f"{env_var} is required and must not be empty; set it in the "
            "environment before starting the service."
        )
    if cleaned.lower() in _PLACEHOLDER_SECRETS:
        raise ValueError(
            f"{env_var} uses the forbidden placeholder value {cleaned!r}; "
            "set a unique secret in the environment before starting."
        )
    return cleaned


def _require_url(env_var: str, value: str | None) -> str:
    cleaned = (value or "").strip()
    if not cleaned:
        raise ValueError(
            f"{env_var} is required and must not be empty; set it in the "
            "environment before starting the service."
        )
    lowered = cleaned.lower()
    if "guest:guest" in lowered:
        raise ValueError(
            f"{env_var} uses the insecure default credential "
            "'guest:guest'; set unique credentials in the environment "
            "before starting."
        )
    if "changeme" in lowered or "change-me" in lowered:
        raise ValueError(
            f"{env_var} contains a placeholder credential; set a real "
            "connection string in the environment before starting."
        )
    return cleaned


class ConsumerSettings(BaseSettings):
    app_id: str = "app-abc123"
    telemetry_service_token: str = ""
    # Chave pública RS256 usada para validar tickets de WebSocket emitidos
    # pelo identity_api. Vazio faz o WS falhar fechado (4401).
    jwt_public_key: str = ""
    rabbit_url: str = ""
    rabbit_prefetch_count: int = 10
    rabbit_connect_max_attempts: int = 5
    rabbit_connect_backoff_seconds: float = 1.0
    consumer_max_retries: int = 3
    consumer_retry_backoff_seconds: float = 1.0
    consumer_retry_backoff_max_seconds: float = 30.0
    consumer_handler_timeout_seconds: float = 30.0
    db_host: str = "timescaledb"
    db_port: int = 5432
    db_user: str = "tenant"
    db_password: str = ""
    db_name: str = "tenantdb"
    # Motor de regras (#94): avaliação best-effort a cada telemetria inserida.
    rules_enabled: bool = True
    rules_refresh_seconds: float = 30.0
    rules_failure_backoff_seconds: float = 5.0
    http_host: str = "0.0.0.0"
    http_port: int = 8000

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    @field_validator("rabbit_url")
    @classmethod
    def _validate_rabbit_url(cls, value: str) -> str:
        return _require_url("RABBIT_URL", value)

    @field_validator("telemetry_service_token")
    @classmethod
    def _validate_telemetry_service_token(cls, value: str) -> str:
        return _require_secret("TELEMETRY_SERVICE_TOKEN", value)

    @field_validator("jwt_public_key")
    @classmethod
    def _normalize_jwt_public_key(cls, value: str) -> str:
        return (value or "").replace("\\n", "\n").strip()

    @field_validator("db_password")
    @classmethod
    def _validate_db_password(cls, value: str) -> str:
        return _require_secret("DB_PASSWORD", value)

    @field_validator("rules_refresh_seconds")
    @classmethod
    def _validate_rules_refresh_seconds(cls, value: float) -> float:
        if value <= 0:
            raise ValueError(
                "RULES_REFRESH_SECONDS must be greater than zero."
            )
        return value

    @field_validator("rules_failure_backoff_seconds")
    @classmethod
    def _validate_rules_failure_backoff_seconds(cls, value: float) -> float:
        if value < 0:
            raise ValueError(
                "RULES_FAILURE_BACKOFF_SECONDS must not be negative."
            )
        return value

    @property
    def rabbit_exchange(self) -> str:
        return f"linx.telemetry.{self.app_id}"

    @property
    def queue_name(self) -> str:
        return f"linx.telemetry.{self.app_id}"

    @property
    def dead_letter_queue_name(self) -> str:
        return f"linx.telemetry.{self.app_id}.dlq"

    @property
    def dead_letter_exchange_name(self) -> str:
        return f"linx.telemetry.{self.app_id}.dlx"

    @property
    def binding_key(self) -> str:
        return f"application.{self.app_id}.#"
