"""Helpers da credencial de leitura de telemetria (#TBD)."""

import json

from linx_shared.security.secrets import (
    decrypt_secret,
    load_secret_encryption_key,
)

from control_api.config import settings
from control_api.telemetry_read_credentials import (
    ENDPOINT_PATH,
    TOKEN_PREFIX,
    decrypt_credentials,
    encrypt_credentials,
    generate_read_token,
    hash_read_token,
)


def test_generate_read_token_format_and_hash():
    token, token_prefix, token_hash = generate_read_token()

    assert token.startswith(TOKEN_PREFIX)
    assert len(token) > len(TOKEN_PREFIX) + 32
    assert token_prefix == token[: len(TOKEN_PREFIX) + 8]
    assert token.startswith(token_prefix)
    assert token_hash == hash_read_token(token)
    assert len(token_hash) == 64
    assert token not in token_hash


def test_generate_read_token_is_unique():
    first = generate_read_token()
    second = generate_read_token()
    assert first[0] != second[0]
    assert first[2] != second[2]


def test_credentials_encrypted_roundtrip_without_plaintext_token():
    token, token_prefix, token_hash = generate_read_token()

    blob = encrypt_credentials(token_hash, token_prefix)

    assert token.encode() not in blob
    assert token_hash.encode() not in blob
    key = load_secret_encryption_key(settings.linx_encryption_key)
    envelope = decrypt_secret(blob.decode("utf-8"), key)
    assert json.loads(envelope) == {
        "token_hash": token_hash,
        "token_prefix": token_prefix,
    }
    assert decrypt_credentials(blob) == {
        "token_hash": token_hash,
        "token_prefix": token_prefix,
    }


def test_decrypt_credentials_corruption_returns_empty():
    assert decrypt_credentials(None) == {}
    assert decrypt_credentials(b"not-an-envelope") == {}


def test_endpoint_path_constant():
    assert ENDPOINT_PATH == "/ext/telemetry"
