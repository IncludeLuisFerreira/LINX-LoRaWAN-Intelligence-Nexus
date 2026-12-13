"""Helpers de segredo da API externa (#375).

Consolida a chave de API por aplicação e o token interno derivado por
``app_id`` num único módulo canônico. A chave completa só existe na
criação/rotação: o banco guarda apenas o ``key_prefix`` (lookup) e o
``key_hash`` (HMAC-SHA256 com pepper). A comparação é feita em tempo
constante por ``hmac.compare_digest``.
"""

import base64
import hashlib
import hmac
import secrets

KEY_PREFIX = "linx_live_"
RANDOM_BYTES = 32
PREFIX_RANDOM_LENGTH = 8
HASH_VERSION = 1
APP_SERVICE_TOKEN_PEPPER_ENV = "APP_SERVICE_TOKEN_PEPPER"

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


def parse_api_key_prefix(key: str) -> str:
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


def derive_app_service_token(app_id: str, pepper: str) -> str:
    """Deriva o token interno da aplicação a partir do ``app_id``.

    ``pepper`` é o segredo compartilhado (``APP_SERVICE_TOKEN_PEPPER``) e
    ``app_id`` é a mensagem. O resultado é base64url sem padding, adequado
    para variável de ambiente.
    """
    cleaned_app_id = (app_id or "").strip()
    if not cleaned_app_id:
        raise ValueError("app_id is required to derive the app token")
    if not pepper:
        raise ValueError("APP_SERVICE_TOKEN_PEPPER is required")

    digest = hmac.new(
        pepper.encode("utf-8"),
        cleaned_app_id.encode("utf-8"),
        hashlib.sha256,
    ).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def app_service_token_matches(
    provided_token: str,
    app_id: str,
    pepper: str,
) -> bool:
    """Compara em tempo constante ``provided_token`` com o derivado do app."""
    if not provided_token or not pepper:
        return False
    try:
        expected = derive_app_service_token(app_id, pepper)
    except ValueError:
        return False
    return hmac.compare_digest(
        provided_token.encode("utf-8"), expected.encode("utf-8")
    )
