"""Criptografia do `app_key` dos dispositivos em repouso (#85).

O blob armazenado no banco é versionado. A versão 2 tem o formato
``versão + key-id + nonce + ciphertext/tag``; o ``key-id`` (SHA-256 da chave
mestra truncado em 4 bytes) permite identificar qual chave gerou o blob sem
tentar descriptografar e falhar, o que habilita rotação de chave. A versão 1
(``versão + nonce + ciphertext/tag``, sem key-id) continua aceita na leitura
para não invalidar blobs gravados antes desta mudança. A chave mestra vem de
``APP_KEY_ENCRYPTION_KEY`` (32 bytes em hex ou base64).
"""

import base64
import binascii
import hashlib
import hmac
import secrets

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

APP_KEY_ENCRYPTION_KEY_ENV = "APP_KEY_ENCRYPTION_KEY"
LEGACY_ENCRYPTION_KEY_ENV = "ENCRYPTION_KEY"
FORMAT_VERSION_V1 = b"\x01"
FORMAT_VERSION_V2 = b"\x02"
FORMAT_VERSION = FORMAT_VERSION_V2
KEY_SIZE = 32
KEY_ID_SIZE = 4
NONCE_SIZE = 12
TAG_SIZE = 16
MIN_BLOB_SIZE_V1 = len(FORMAT_VERSION_V1) + NONCE_SIZE + TAG_SIZE
MIN_BLOB_SIZE_V2 = len(FORMAT_VERSION_V2) + KEY_ID_SIZE + NONCE_SIZE + TAG_SIZE
# Menor blob aceito na leitura: a versão 1 é o formato legado mais curto.
MIN_BLOB_SIZE = MIN_BLOB_SIZE_V1


class AppKeyCryptoError(ValueError):
    """Falha ao carregar a chave mestra ou processar um `app_key`."""


def load_app_key_encryption_key(raw: str) -> bytes:
    """Decodifica a chave mestra em hex (64 chars) ou base64 (32 bytes)."""
    value = (raw or "").strip()
    if not value:
        raise AppKeyCryptoError(
            f"{APP_KEY_ENCRYPTION_KEY_ENV} is required and must not be empty"
        )

    key: bytes | None = None
    if len(value) == KEY_SIZE * 2:
        try:
            key = bytes.fromhex(value)
        except ValueError:
            key = None

    if key is None:
        try:
            key = base64.b64decode(value, validate=True)
        except (binascii.Error, ValueError):
            raise AppKeyCryptoError(
                f"{APP_KEY_ENCRYPTION_KEY_ENV} must be 64 hex characters "
                "or base64 encoding 32 bytes"
            ) from None

    if len(key) != KEY_SIZE:
        raise AppKeyCryptoError(
            f"{APP_KEY_ENCRYPTION_KEY_ENV} must decode to exactly "
            f"{KEY_SIZE} bytes"
        )
    return key


def _validate_key(key: bytes) -> None:
    if not isinstance(key, bytes) or len(key) != KEY_SIZE:
        raise AppKeyCryptoError(
            f"encryption key must be exactly {KEY_SIZE} bytes"
        )


def key_id(key: bytes) -> bytes:
    """Identificador curto e estável da chave mestra (4 bytes)."""
    _validate_key(key)
    return hashlib.sha256(key).digest()[:KEY_ID_SIZE]


def encrypt_app_key(app_key: str, key: bytes) -> bytes:
    """Criptografa um `app_key` de 32 caracteres hex com AES-256-GCM."""
    _validate_key(key)
    try:
        plaintext = bytes.fromhex(app_key)
    except (TypeError, ValueError):
        raise AppKeyCryptoError(
            "app_key must be a 32-character hexadecimal string"
        ) from None
    if len(plaintext) != 16:
        raise AppKeyCryptoError(
            "app_key must be a 32-character hexadecimal string"
        )

    nonce = secrets.token_bytes(NONCE_SIZE)
    ciphertext = AESGCM(key).encrypt(nonce, plaintext, None)
    return FORMAT_VERSION_V2 + key_id(key) + nonce + ciphertext


def decrypt_app_key(blob: bytes, key: bytes) -> str:
    """Descriptografa o blob e devolve o `app_key` em hex minúsculo."""
    _validate_key(key)
    if not isinstance(blob, (bytes, bytearray, memoryview)):
        raise AppKeyCryptoError("app_key blob must be bytes")

    data = bytes(blob)
    version = data[:1]

    if version == FORMAT_VERSION_V2:
        if len(data) < MIN_BLOB_SIZE_V2:
            raise AppKeyCryptoError("app_key blob is truncated")
        key_id_end = 1 + KEY_ID_SIZE
        stored_key_id = data[1:key_id_end]
        if not hmac.compare_digest(stored_key_id, key_id(key)):
            raise AppKeyCryptoError(
                "could not decrypt app_key: wrong key "
                "(key identifier mismatch)"
            )
        nonce_start = 1 + KEY_ID_SIZE
    elif version == FORMAT_VERSION_V1:
        if len(data) < MIN_BLOB_SIZE_V1:
            raise AppKeyCryptoError("app_key blob is truncated")
        nonce_start = 1
    else:
        raise AppKeyCryptoError("unsupported app_key encryption version")

    nonce_end = nonce_start + NONCE_SIZE
    nonce = data[nonce_start:nonce_end]
    ciphertext = data[nonce_end:]
    try:
        plaintext = AESGCM(key).decrypt(nonce, ciphertext, None)
    except InvalidTag:
        raise AppKeyCryptoError(
            "could not decrypt app_key: wrong key or corrupted blob"
        ) from None
    if len(plaintext) != 16:
        raise AppKeyCryptoError("decrypted app_key has an invalid length")
    return plaintext.hex()
