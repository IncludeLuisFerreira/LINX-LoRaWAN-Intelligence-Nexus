import base64

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from identity_api.crypto import (
    FORMAT_VERSION_V1,
    FORMAT_VERSION_V2,
    AppKeyCryptoError,
    decrypt_app_key,
    encrypt_app_key,
    key_id,
    load_app_key_encryption_key,
)

APP_KEY = "00112233445566778899aabbccddeeff"
KEY = b"\x11" * 32


def _legacy_v1_blob(app_key: str, key: bytes) -> bytes:
    """Blob no formato antigo (sem key-id), como gravado antes do #85."""
    nonce = b"\x00" * 12
    ciphertext = AESGCM(key).encrypt(nonce, bytes.fromhex(app_key), None)
    return FORMAT_VERSION_V1 + nonce + ciphertext


def test_encrypt_decrypt_round_trip() -> None:
    blob = encrypt_app_key(APP_KEY, KEY)

    assert decrypt_app_key(blob, KEY) == APP_KEY
    assert APP_KEY.encode() not in blob
    assert bytes.fromhex(APP_KEY) not in blob


def test_encrypted_blob_has_version_and_key_id() -> None:
    blob = encrypt_app_key(APP_KEY, KEY)

    assert blob[:1] == FORMAT_VERSION_V2
    assert blob[1:5] == key_id(KEY)
    assert blob[1:5] != key_id(b"\x22" * 32)


def test_decrypt_accepts_legacy_v1_blob() -> None:
    blob = _legacy_v1_blob(APP_KEY, KEY)

    assert decrypt_app_key(blob, KEY) == APP_KEY


def test_decrypt_rejects_blob_from_different_key_id() -> None:
    blob = encrypt_app_key(APP_KEY, KEY)

    with pytest.raises(AppKeyCryptoError, match="wrong key"):
        decrypt_app_key(blob, b"\x22" * 32)


def test_encryption_uses_random_nonce_per_operation() -> None:
    first = encrypt_app_key(APP_KEY, KEY)
    second = encrypt_app_key(APP_KEY, KEY)

    assert first != second
    assert first[1:13] != second[1:13]
    assert decrypt_app_key(first, KEY) == APP_KEY
    assert decrypt_app_key(second, KEY) == APP_KEY


def test_decrypt_rejects_wrong_key() -> None:
    blob = encrypt_app_key(APP_KEY, KEY)

    with pytest.raises(AppKeyCryptoError, match="wrong key"):
        decrypt_app_key(blob, b"\x22" * 32)


def test_decrypt_rejects_tampered_blob() -> None:
    blob = encrypt_app_key(APP_KEY, KEY)
    tampered = blob[:-1] + bytes([blob[-1] ^ 0x01])

    with pytest.raises(AppKeyCryptoError, match="wrong key"):
        decrypt_app_key(tampered, KEY)


def test_decrypt_rejects_unknown_version() -> None:
    blob = b"\x03" + encrypt_app_key(APP_KEY, KEY)[1:]

    with pytest.raises(AppKeyCryptoError, match="version"):
        decrypt_app_key(blob, KEY)


@pytest.mark.parametrize("blob", [b"\x01short", b"\x02short"])
def test_decrypt_rejects_truncated_blob(blob: bytes) -> None:
    with pytest.raises(AppKeyCryptoError, match="truncated"):
        decrypt_app_key(blob, KEY)


def test_encrypt_rejects_invalid_app_key() -> None:
    with pytest.raises(AppKeyCryptoError, match="32-character hexadecimal"):
        encrypt_app_key("not-hex", KEY)


def test_load_key_accepts_hex_and_base64() -> None:
    assert load_app_key_encryption_key("11" * 32) == KEY
    assert load_app_key_encryption_key(base64.b64encode(KEY).decode()) == KEY


@pytest.mark.parametrize("value", ["", "   ", "abc", "11" * 16])
def test_load_key_rejects_invalid_values(value: str) -> None:
    with pytest.raises(AppKeyCryptoError):
        load_app_key_encryption_key(value)
