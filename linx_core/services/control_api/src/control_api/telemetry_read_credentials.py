"""Credencial dedicada de leitura de telemetria por aplicação.

O token completo (``linx_brd_<token_urlsafe(32)>``) só existe na criação ou
rotação. O banco guarda apenas o hash SHA-256 e o prefixo de exibição,
cifrados com ``LINX_ENCRYPTION_KEY`` via ``encrypt_secret``.
"""

from __future__ import annotations

import hashlib
import json
import secrets
from typing import Any

from linx_shared.security.secrets import (
    SecretEncryptionError,
    decrypt_secret,
    encrypt_secret,
    load_secret_encryption_key,
)

from control_api.config import settings

TOKEN_PREFIX = "linx_brd_"
DISPLAY_PREFIX_RANDOM_LENGTH = 8
ENDPOINT_PATH = "/ext/telemetry"


def hash_read_token(token: str) -> str:
    """Calcula ``sha256(token.encode()).hexdigest()``."""
    return hashlib.sha256(token.encode()).hexdigest()


def generate_read_token() -> tuple[str, str, str]:
    """Gera ``(token, token_prefix, token_hash)`` de alta entropia."""
    token = TOKEN_PREFIX + secrets.token_urlsafe(32)
    token_prefix = token[: len(TOKEN_PREFIX) + DISPLAY_PREFIX_RANDOM_LENGTH]
    return token, token_prefix, hash_read_token(token)


def encrypt_credentials(token_hash: str, token_prefix: str) -> bytes:
    """Cifra ``{"token_hash", "token_prefix"}`` num envelope AES-GCM."""
    key = load_secret_encryption_key(settings.linx_encryption_key)
    payload = json.dumps(
        {"token_hash": token_hash, "token_prefix": token_prefix}
    )
    return encrypt_secret(payload, key).encode("utf-8")


def decrypt_credentials(blob: bytes | None) -> dict[str, str]:
    """Descriptografa as credenciais em memória; corrupção vira ``{}``."""
    if not blob:
        return {}
    key = load_secret_encryption_key(settings.linx_encryption_key)
    try:
        raw = decrypt_secret(blob.decode("utf-8"), key)
        data: Any = json.loads(raw)
    except (
        SecretEncryptionError,
        UnicodeDecodeError,
        ValueError,
        TypeError,
        json.JSONDecodeError,
    ):
        return {}
    if not isinstance(data, dict):
        return {}
    result: dict[str, str] = {}
    for field in ("token_hash", "token_prefix"):
        value = data.get(field)
        if isinstance(value, str):
            result[field] = value
    return result
