"""Criptografia do `app_key` dos dispositivos em repouso (#85).

O blob armazenado no banco tem o formato ``versão + nonce + ciphertext/tag``.
A versão permite evoluir o algoritmo sem confundir blobs antigos. A chave
mestra vem de ``APP_KEY_ENCRYPTION_KEY`` (32 bytes em hex ou base64).
"""

import base64
import binascii
import secrets

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

APP_KEY_ENCRYPTION_KEY_ENV = "APP_KEY_ENCRYPTION_KEY"
LEGACY_ENCRYPTION_KEY_ENV = "ENCRYPTION_KEY"
FORMAT_VERSION = b"\x01"
KEY_SIZE = 32
NONCE_SIZE = 12
TAG_SIZE = 16
MIN_BLOB_SIZE = len(FORMAT_VERSION) + NONCE_SIZE + TAG_SIZE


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
    return FORMAT_VERSION + nonce + ciphertext


def decrypt_app_key(blob: bytes, key: bytes) -> str:
    """Descriptografa o blob e devolve o `app_key` em hex minúsculo."""
    _validate_key(key)
    if not isinstance(blob, (bytes, bytearray, memoryview)):
        raise AppKeyCryptoError("app_key blob must be bytes")

    data = bytes(blob)
    if len(data) < MIN_BLOB_SIZE:
        raise AppKeyCryptoError("app_key blob is truncated")
    version_size = len(FORMAT_VERSION)
    nonce_end = version_size + NONCE_SIZE
    if data[:version_size] != FORMAT_VERSION:
        raise AppKeyCryptoError("unsupported app_key encryption version")

    nonce = data[version_size:nonce_end]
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
