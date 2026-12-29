"""Primitivas compartilhadas de rotação gradual de credenciais (#451).

Inclui:
- vetores de derivação v1 (congelados) e v>=2 por tipo de credencial;
- parser estrito de keyrings versionados (``*_SECRETS``) e de URLs AMQP;
- fingerprint de token e helpers de verificação em janela de grace.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import unquote, urlsplit

from linx_shared.core.mqtt import (
    derive_mqtt_tenant_password,
    mqtt_tenant_role_version,
    mqtt_tenant_user_version,
)
from linx_shared.core.rabbitmq import (
    derive_tenant_password,
    tenant_user_version,
)
from linx_shared.security.secrets import (
    app_service_token_matches,
    app_service_token_matches_grace,
    derive_app_service_token,
)

CREDENTIAL_RABBITMQ = "rabbitmq"
CREDENTIAL_MQTT = "mqtt"
CREDENTIAL_APP_SERVICE_TOKEN = "app_service_token"
CREDENTIAL_TYPES = (
    CREDENTIAL_RABBITMQ,
    CREDENTIAL_MQTT,
    CREDENTIAL_APP_SERVICE_TOKEN,
)

LEGACY_VERSION = 1


class CredentialKeyringError(ValueError):
    """Keyring versionado inválido ou versão de segredo ausente."""


def parse_secret_keyring(raw: str | None) -> dict[int, str]:
    """Interpreta um keyring versionado de variável de ambiente.

    Formatos aceitos:
    - JSON objeto ``{"1": "segredo", "2": "segredo"}``;
    - pares separados por vírgula/quebra de linha/ponto e vírgula:
      ``1=segredo,2=outro``, ``v2:segredo``.

    Retorna dict version -> segredo. Versões são inteiros >= 0 e segredos
    não podem ser vazios.
    """
    text = (raw or "").strip()
    if not text:
        return {}
    entries: dict[int, str] = {}
    if text.startswith("{"):
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise CredentialKeyringError("invalid keyring JSON") from exc
        if not isinstance(data, dict):
            raise CredentialKeyringError("keyring JSON must be an object")
        items = list(data.items())
        for key, value in items:
            entries[_parse_version(key)] = _validate_secret_value(value)
        return entries

    tokens = [part.strip() for part in re.split(r"[,;\n\r]+", text)]
    for index, token in enumerate(tokens, start=1):
        if not token:
            continue
        match = re.fullmatch(r"v?(0|[1-9][0-9]*)\s*[:=]\s*(.+)", token)
        if match is None:
            # Nunca ecoar o conteúdo: pode conter o próprio segredo.
            raise CredentialKeyringError(
                f"invalid keyring entry at index {index}"
            )
        version = int(match.group(1))
        secret = _validate_secret_value(match.group(2).strip())
        entries[version] = secret
    return entries


def _parse_version(value: object) -> int:
    if isinstance(value, bool):
        raise CredentialKeyringError("invalid keyring version")
    if isinstance(value, int):
        version = value
    else:
        match = re.fullmatch(r"\s*v?(0|[1-9][0-9]*)\s*", str(value))
        if match is None:
            # Nunca ecoar o conteúdo: pode conter segredo/credencial.
            raise CredentialKeyringError("invalid keyring version")
        version = int(match.group(1))
    if version < 0:
        raise CredentialKeyringError("keyring version must be non-negative")
    return version


def _validate_secret_value(value: object) -> str:
    if not isinstance(value, str):
        raise CredentialKeyringError("keyring secret must be a string")
    secret = value.strip()
    if not secret:
        raise CredentialKeyringError("keyring secret must not be empty")
    return secret


def resolve_keyring_secret(
    entries: dict[int, str],
    version: int,
    *,
    fallback_secret: str = "",
    env_name: str = "credential keyring",
) -> str:
    """Resolve o segredo da versão, com fallback global só para v0/v1."""
    if version < 0:
        raise CredentialKeyringError("credential version must be non-negative")
    if version in entries:
        return entries[version]
    if version <= LEGACY_VERSION:
        secret = (fallback_secret or "").strip()
        if not secret:
            raise CredentialKeyringError(
                f"{env_name} has no secret for version {version} and no "
                "legacy fallback is configured"
            )
        return secret
    raise CredentialKeyringError(
        f"{env_name} has no secret configured for version {version}"
    )


def derive_credential(
    credential_type: str,
    app_id: str,
    secret: str,
    version: int = 1,
) -> str:
    """Deriva a credencial do tipo informado na versão informada."""
    cleaned = (app_id or "").strip()
    if not cleaned:
        raise ValueError("app_id is required to derive a credential")
    if not secret:
        raise ValueError("secret is required to derive a credential")
    if credential_type == CREDENTIAL_RABBITMQ:
        return derive_tenant_password(cleaned, secret, version=version)
    if credential_type == CREDENTIAL_MQTT:
        return derive_mqtt_tenant_password(cleaned, secret, version=version)
    if credential_type == CREDENTIAL_APP_SERVICE_TOKEN:
        return derive_app_service_token(cleaned, secret, version=version)
    raise ValueError(f"unsupported credential type: {credential_type}")


def credential_username(
    credential_type: str, app_id: str, version: int = 1
) -> str:
    """Username versionado (RabbitMQ/MQTT); token não tem username."""
    if credential_type == CREDENTIAL_RABBITMQ:
        return tenant_user_version(app_id, version)
    if credential_type == CREDENTIAL_MQTT:
        return mqtt_tenant_user_version(app_id, version)
    raise ValueError(f"credential type has no username: {credential_type}")


def credential_role_name(
    credential_type: str, app_id: str, version: int = 1
) -> str:
    if credential_type != CREDENTIAL_MQTT:
        raise ValueError("only mqtt credentials have roles")
    return mqtt_tenant_role_version(app_id, version)


def token_fingerprint(token: str) -> str:
    """Fingerprint não reversível para confirmação de aplicação."""
    return hashlib.sha256((token or "").encode("utf-8")).hexdigest()


def verify_app_service_token_rotation(
    provided_token: str,
    app_id: str,
    *,
    current_pepper: str,
    current_version: int = 1,
    previous_pepper: str | None = None,
    previous_version: int | None = None,
    grace_until: datetime | None = None,
    now: datetime | None = None,
) -> bool:
    return app_service_token_matches_grace(
        provided_token,
        app_id,
        current_pepper,
        current_version=current_version,
        previous_pepper=previous_pepper,
        previous_version=previous_version,
        grace_until=grace_until,
        now=now,
    )


@dataclass(frozen=True)
class RabbitURLParts:
    scheme: str
    username: str
    password: str
    host: str
    port: int | None
    vhost: str


def parse_rabbitmq_url(url: str) -> RabbitURLParts:
    """Parser estrito de URL AMQP sem mascarar erros de validação."""
    if not isinstance(url, str) or not url.strip():
        raise ValueError("AMQP URL is required")
    cleaned = url.strip()
    # urlsplit não reconhece esquemas amqp como hierárquicos por padrão?
    # Reconhece via scheme://; validamos estritamente os componentes.
    parsed = urlsplit(cleaned)
    if parsed.scheme not in {"amqp", "amqps"}:
        raise ValueError("AMQP URL must use amqp:// or amqps://")
    if not parsed.hostname:
        raise ValueError("AMQP URL must include a host")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("AMQP URL has an invalid port") from exc
    username = unquote(parsed.username or "")
    password = unquote(parsed.password or "")
    if not username or not password:
        raise ValueError("AMQP URL must include username and password")
    raw_path = parsed.path or ""
    vhost = unquote(raw_path[1:]) if raw_path.startswith("/") else raw_path
    if vhost == "":
        vhost = "/"
    return RabbitURLParts(
        scheme=parsed.scheme,
        username=username,
        password=password,
        host=parsed.hostname,
        port=port,
        vhost=vhost,
    )


def parse_dynsec_response(
    response: dict | None, *, command: str | None = None
) -> None:
    """Valida uma resposta dynsec sem ofuscar erros desconhecidos.

    Respostas ``already exists``/``not found`` são consideradas idempotentes;
    qualquer outro erro (ou formato inválido) levanta ``ValueError``.
    """
    if not isinstance(response, dict):
        raise ValueError("invalid dynsec response")
    error = response.get("error")
    if not error:
        return
    text = str(error)
    lowered = text.lower()
    if "already exists" in lowered or "duplicate" in lowered:
        return
    if "not found" in lowered or "does not exist" in lowered:
        return
    prefix = f"{command}: " if command else ""
    raise ValueError(f"{prefix}{text}")


def current_time_utc() -> datetime:
    return datetime.now(timezone.utc)


# Reexports para consumidores que só precisam dos vetores por tipo.
__all__ = [
    "CREDENTIAL_APP_SERVICE_TOKEN",
    "CREDENTIAL_MQTT",
    "CREDENTIAL_RABBITMQ",
    "CREDENTIAL_TYPES",
    "LEGACY_VERSION",
    "CredentialKeyringError",
    "RabbitURLParts",
    "app_service_token_matches",
    "credential_role_name",
    "credential_username",
    "current_time_utc",
    "derive_credential",
    "parse_dynsec_response",
    "parse_rabbitmq_url",
    "parse_secret_keyring",
    "resolve_keyring_secret",
    "token_fingerprint",
    "verify_app_service_token_rotation",
]
