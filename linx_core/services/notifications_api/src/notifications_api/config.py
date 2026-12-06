from pathlib import Path
from typing import Literal

from linx_shared.core.config import Settings, require_secret
from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
)
from pydantic_settings import SettingsConfigDict

# Arquivo .env único na raiz de linx_core, carregado por caminho absoluto
# para funcionar independentemente do diretório de trabalho.
_ENV_FILE = Path(__file__).resolve().parents[4] / ".env"

NotificationChannel = Literal["telegram", "email"]


def _clean_recipients(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        raw = value.split(",")
    elif isinstance(value, (list, tuple, set)):
        raw = list(value)
    else:
        return [str(value).strip()] if str(value).strip() else []

    cleaned: list[str] = []
    for item in raw:
        address = str(item).strip()
        if address and address not in cleaned:
            cleaned.append(address)
    return cleaned


class ApplicationNotificationConfig(BaseModel):
    """Canais e destinos de uma aplicação específica."""

    model_config = ConfigDict(extra="forbid")

    channels: list[NotificationChannel] = Field(default_factory=list)
    telegram_chat_id: str | None = None
    email_to: list[str] = Field(default_factory=list)

    @field_validator("telegram_chat_id")
    @classmethod
    def _strip_chat_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = str(value).strip()
        return cleaned or None

    @field_validator("email_to", mode="before")
    @classmethod
    def _normalize_email_to(cls, value: object) -> list[str]:
        return _clean_recipients(value)

    @field_validator("channels")
    @classmethod
    def _dedupe_channels(
        cls, value: list[NotificationChannel]
    ) -> list[NotificationChannel]:
        channels: list[NotificationChannel] = []
        for channel in value:
            if channel not in channels:
                channels.append(channel)
        return channels


class NotificationSettings(Settings):
    environment: Literal["development", "staging", "production"] = (
        "development"
    )

    notifications_service_token: str = Field(default="", repr=False)

    telegram_bot_token: str = Field(default="", repr=False)
    telegram_api_base_url: str = "https://api.telegram.org"
    telegram_timeout_seconds: float = 8.0
    telegram_default_chat_id: str = ""

    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = Field(default="", repr=False)
    smtp_from: str = ""
    smtp_starttls: bool = Field(
        default=True,
        validation_alias=AliasChoices("SMTP_STARTTLS", "SMTP_USE_TLS"),
    )
    smtp_ssl: bool = Field(
        default=False,
        validation_alias=AliasChoices("SMTP_SSL", "SMTP_USE_SSL"),
    )
    smtp_timeout_seconds: float = 8.0

    notification_default_channels: list[NotificationChannel] = Field(
        default_factory=list
    )
    notification_default_email_to: list[str] = Field(default_factory=list)
    notification_apps: dict[str, ApplicationNotificationConfig] = Field(
        default_factory=dict
    )

    model_config = SettingsConfigDict(
        env_file=_ENV_FILE,
        extra="ignore",
        populate_by_name=True,
    )

    @field_validator("environment", mode="before")
    @classmethod
    def _normalize_environment(cls, value: str) -> str:
        normalized = str(value).strip().lower()
        if normalized not in {"development", "staging", "production"}:
            raise ValueError(
                "ENVIRONMENT must be development, staging or production."
            )
        return normalized

    @field_validator("notifications_service_token")
    @classmethod
    def _validate_service_token(cls, value: str) -> str:
        return require_secret(
            "NOTIFICATIONS_SERVICE_TOKEN", value, min_length=32
        )

    @field_validator("telegram_api_base_url")
    @classmethod
    def _normalize_api_base_url(cls, value: str) -> str:
        cleaned = (value or "").strip().rstrip("/")
        if not cleaned:
            raise ValueError("TELEGRAM_API_BASE_URL must not be empty.")
        return cleaned

    @field_validator("telegram_default_chat_id", "smtp_host", "smtp_user")
    @classmethod
    def _strip_optional_text(cls, value: str) -> str:
        return (value or "").strip()

    @field_validator("smtp_from")
    @classmethod
    def _strip_smtp_from(cls, value: str) -> str:
        return (value or "").strip()

    @field_validator(
        "telegram_timeout_seconds",
        "smtp_timeout_seconds",
    )
    @classmethod
    def _validate_positive_float(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("timeout must be greater than zero")
        return value

    @field_validator("smtp_port")
    @classmethod
    def _validate_smtp_port(cls, value: int) -> int:
        if not 1 <= value <= 65535:
            raise ValueError("SMTP_PORT must be between 1 and 65535")
        return value

    @field_validator("notification_default_channels")
    @classmethod
    def _dedupe_default_channels(
        cls, value: list[NotificationChannel]
    ) -> list[NotificationChannel]:
        channels: list[NotificationChannel] = []
        for channel in value:
            if channel not in channels:
                channels.append(channel)
        return channels

    @field_validator("notification_default_email_to", mode="before")
    @classmethod
    def _normalize_default_email_to(cls, value: object) -> list[str]:
        return _clean_recipients(value)

    @field_validator("notification_apps")
    @classmethod
    def _normalize_app_keys(
        cls, value: dict[str, ApplicationNotificationConfig]
    ) -> dict[str, ApplicationNotificationConfig]:
        return {
            str(key).strip().lower(): config
            for key, config in value.items()
            if str(key).strip()
        }


settings = NotificationSettings()
