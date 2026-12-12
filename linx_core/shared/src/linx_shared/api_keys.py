"""Helpers da chave de API da API externa (#367).

A chave completa só existe na criação/rotação: o banco guarda apenas o
``key_prefix`` (lookup) e o ``key_hash`` (HMAC-SHA256 com pepper). A
comparação é feita em tempo constante por ``hmac.compare_digest``.
"""

import base64
import hashlib
import hmac
import secrets

KEY_PREFIX = "linx_live_"
RANDOM_BYTES = 32
PREFIX_RANDOM_LENGTH = 8
HASH_VERSION = 1

SCOPE_ALLOWLIST: frozenset[str] = frozenset(
    {
        "apps:read",
        "devices:read",
        "devices:write",
        "alerts:read",
        "downlinks:write",
        "telemetry:read",
        "webhooks:read",
        "webhooks:write",
    }
)


def generate_api_key() -> str:
    """Gera ``linx_live_<43 chars base64url sem padding>``."""
    token = secrets.token_bytes(RANDOM_BYTES)
    segment = base64.urlsafe_b64encode(token).rstrip(b"=").decode("ascii")
    return KEY_PREFIX + segment


def key_prefix_from_key(key: str) -> str:
    """Devolve os 18 chars usados para lookup da credencial."""
    start = len(KEY_PREFIX)
    end = start + PREFIX_RANDOM_LENGTH
    return KEY_PREFIX + key[start:end]


def hash_api_key(key: str, pepper: str, version: int = HASH_VERSION) -> bytes:
    """Calcula ``HMAC-SHA256(pepper, chave_completa)``."""
    if version != HASH_VERSION:
        raise ValueError(f"unsupported API key hash version: {version}")
    return hmac.new(
        pepper.encode("utf-8"), key.encode("utf-8"), hashlib.sha256
    ).digest()


def verify_api_key(
    key: str,
    key_hash: bytes,
    pepper: str,
    version: int = HASH_VERSION,
) -> bool:
    """Compara o hash calculado com o armazenado em tempo constante."""
    return hmac.compare_digest(hash_api_key(key, pepper, version), key_hash)


def validate_scopes(scopes: list[str]) -> None:
    """Levanta ``ValueError`` se algum escopo estiver fora da allowlist."""
    unknown = [scope for scope in scopes if scope not in SCOPE_ALLOWLIST]
    if unknown:
        raise ValueError(f"unknown scope(s): {', '.join(unknown)}")
