"""Helpers de segredo da API externa (#375).

Consolida a chave de API por aplicação e o token interno derivado por
``app_id`` num único módulo canônico. A chave completa só existe na
criação/rotação: o banco guarda apenas o ``key_prefix`` (lookup) e o
``key_hash`` (HMAC-SHA256 com pepper). A comparação é feita em tempo
constante por ``hmac.compare_digest``.
"""

import base64
import binascii
import hashlib
import hmac
import secrets
from datetime import datetime, timezone

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

KEY_PREFIX = "linx_live_"
INGEST_TOKEN_PREFIX = "linx_ingest_"
RANDOM_BYTES = 32
PREFIX_RANDOM_LENGTH = 8
HASH_VERSION = 1
APP_SERVICE_TOKEN_PEPPER_ENV = "APP_SERVICE_TOKEN_PEPPER"

# Criptografia reversível de segredos de provedor (#376). O envelope é
# texto versionado, distinto do blob binário do ``app_key``.
SECRET_ENCRYPTION_KEY_ENV = "LINX_ENCRYPTION_KEY"
SECRET_KEY_SIZE = 32
SECRET_NONCE_SIZE = 12
SECRET_KEY_ID_SIZE = 4
SECRET_ENVELOPE_VERSION = "v1"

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
        "network:read",
        "network:write",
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


APP_SERVICE_TOKEN_CREDENTIAL_TYPE = "app_service_token"


def derive_app_service_token(
    app_id: str, pepper: str, version: int = 1
) -> str:
    """Deriva o token interno da aplicação a partir do ``app_id``.

    ``pepper`` é o segredo compartilhado (``APP_SERVICE_TOKEN_PEPPER``) e
    ``app_id`` é a mensagem. O resultado é base64url sem padding, adequado
    para variável de ambiente. A versão 1 é o vetor legado imutável; versões
    >= 2 usam ``v{N}:app_service_token:{app_id}``.
    """
    cleaned_app_id = (app_id or "").strip()
    if not cleaned_app_id:
        raise ValueError("app_id is required to derive the app token")
    if not pepper:
        raise ValueError("APP_SERVICE_TOKEN_PEPPER is required")
    if version < 0:
        raise ValueError("credential version must be non-negative")
    message = (
        cleaned_app_id
        if version <= 1
        else f"v{version}:{APP_SERVICE_TOKEN_CREDENTIAL_TYPE}:{cleaned_app_id}"
    )

    digest = hmac.new(
        pepper.encode("utf-8"),
        message.encode("utf-8"),
        hashlib.sha256,
    ).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def app_service_token_matches(
    provided_token: str,
    app_id: str,
    pepper: str,
    version: int = 1,
) -> bool:
    """Compara em tempo constante ``provided_token`` com o derivado do app."""
    if not provided_token or not pepper:
        return False
    try:
        expected = derive_app_service_token(app_id, pepper, version=version)
    except ValueError:
        return False
    return hmac.compare_digest(
        provided_token.encode("utf-8"), expected.encode("utf-8")
    )


def app_service_token_matches_grace(
    provided_token: str,
    app_id: str,
    current_pepper: str,
    *,
    current_version: int = 1,
    previous_pepper: str | None = None,
    previous_version: int | None = None,
    grace_until: datetime | None = None,
    now: datetime | None = None,
) -> bool:
    """Valida token atual e, dentro da janela de grace, o anterior.

    A comparação é sempre em tempo constante. O token anterior é rejeitado
    após ``grace_until`` (inclusive quando o relógio não está disponível).
    """
    if not provided_token or not current_pepper:
        return False
    matched = app_service_token_matches(
        provided_token, app_id, current_pepper, version=current_version
    )
    if matched:
        return True
    if not previous_pepper:
        return False
    if grace_until is None:
        return False
    reference = now or datetime.now(timezone.utc)
    if grace_until.tzinfo is None:
        grace_until = grace_until.replace(tzinfo=timezone.utc)
    if reference.tzinfo is None:
        reference = reference.replace(tzinfo=timezone.utc)
    if reference >= grace_until:
        return False
    previous = app_service_token_matches(
        provided_token,
        app_id,
        previous_pepper,
        version=previous_version or 1,
    )
    return previous


class SecretEncryptionError(ValueError):
    """Falha ao carregar a chave ou processar o envelope de segredo."""


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(text: str) -> bytes:
    padded = text + "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(padded.encode("ascii"))


def load_secret_encryption_key(raw: str) -> bytes:
    """Decodifica ``LINX_ENCRYPTION_KEY`` em 32 bytes.

    Aceita hex de 64 caracteres ou base64 de 32 bytes. Valores de ambiente
    legados com pelo menos 32 caracteres (mas que não decodificam em 32
    bytes) são derivados via SHA-256, mantendo o contrato ``min_length=32``
    já usado pelo ``ControleSettings``.
    """
    value = (raw or "").strip()
    if not value:
        raise SecretEncryptionError(
            f"{SECRET_ENCRYPTION_KEY_ENV} is required and must not be empty"
        )

    if len(value) == SECRET_KEY_SIZE * 2:
        try:
            return bytes.fromhex(value)
        except ValueError:
            pass

    try:
        decoded = _b64url_decode(value)
    except (binascii.Error, ValueError, UnicodeEncodeError):
        decoded = b""
    if len(decoded) == SECRET_KEY_SIZE:
        return decoded

    if len(value.encode("utf-8")) >= SECRET_KEY_SIZE:
        return hashlib.sha256(value.encode("utf-8")).digest()

    raise SecretEncryptionError(
        f"{SECRET_ENCRYPTION_KEY_ENV} must be 64 hex characters, base64 "
        f"encoding {SECRET_KEY_SIZE} bytes, or at least "
        f"{SECRET_KEY_SIZE} characters"
    )


def _validate_secret_key(key: bytes) -> None:
    if not isinstance(key, bytes) or len(key) != SECRET_KEY_SIZE:
        raise SecretEncryptionError(
            f"encryption key must be exactly {SECRET_KEY_SIZE} bytes"
        )


def _secret_key_id(key: bytes) -> bytes:
    return hashlib.sha256(key).digest()[:SECRET_KEY_ID_SIZE]


def encrypt_secret(plaintext: str, key: bytes) -> str:
    """Criptografa texto com AES-256-GCM em envelope ``v1|...``."""
    _validate_secret_key(key)
    if not isinstance(plaintext, str):
        raise SecretEncryptionError("secret plaintext must be a string")

    nonce = secrets.token_bytes(SECRET_NONCE_SIZE)
    ciphertext = AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), None)
    return "|".join(
        (
            SECRET_ENVELOPE_VERSION,
            _secret_key_id(key).hex(),
            _b64url_encode(nonce),
            _b64url_encode(ciphertext),
        )
    )


def decrypt_secret(blob: str, key: bytes) -> str:
    """Descriptografa o envelope ``v1|key_id|nonce|ciphertext``."""
    _validate_secret_key(key)
    if not isinstance(blob, str):
        raise SecretEncryptionError("secret envelope must be a string")

    parts = blob.split("|")
    if len(parts) != 4:
        raise SecretEncryptionError("invalid secret envelope")
    version, stored_key_id, nonce_text, ciphertext_text = parts
    if version != SECRET_ENVELOPE_VERSION:
        raise SecretEncryptionError(
            f"unsupported secret envelope version: {version}"
        )
    if not hmac.compare_digest(stored_key_id, _secret_key_id(key).hex()):
        raise SecretEncryptionError(
            "could not decrypt secret: wrong key (key identifier mismatch)"
        )

    try:
        nonce = _b64url_decode(nonce_text)
        ciphertext = _b64url_decode(ciphertext_text)
        plaintext = AESGCM(key).decrypt(nonce, ciphertext, None)
    except (InvalidTag, binascii.Error, ValueError):
        raise SecretEncryptionError(
            "could not decrypt secret: wrong key or corrupted blob"
        ) from None
    return plaintext.decode("utf-8")


def generate_ingest_token() -> str:
    """Gera ``linx_ingest_<base64url(32 bytes sem padding)>``."""
    return INGEST_TOKEN_PREFIX + _b64url_encode(
        secrets.token_bytes(RANDOM_BYTES)
    )


def hash_ingest_token(
    token: str, pepper: str, version: int = HASH_VERSION
) -> bytes:
    """Calcula o HMAC-SHA256+pepper do token de ingestão."""
    return hash_api_key(token, pepper, version)


def verify_ingest_token(
    token: str,
    token_hash: bytes,
    pepper: str,
    version: int = HASH_VERSION,
) -> bool:
    """Compara em tempo constante o token com o hash armazenado."""
    return verify_api_key(token, token_hash, pepper, version)
