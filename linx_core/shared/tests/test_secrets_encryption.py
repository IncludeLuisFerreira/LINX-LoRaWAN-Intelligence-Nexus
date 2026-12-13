"""Testes da criptografia reversível de segredos (#376).

O envelope é distinto do blob binário do ``app_key``: texto versionado
``v1|key_id|nonce|ciphertext`` (base64url). O texto claro nunca pode aparecer
na saída e uma chave errada precisa falhar de forma explícita.
"""

import base64

import pytest

from linx_shared.security.secrets import (
    INGEST_TOKEN_PREFIX,
    SecretEncryptionError,
    decrypt_secret,
    encrypt_secret,
    generate_ingest_token,
    hash_ingest_token,
    load_secret_encryption_key,
    verify_ingest_token,
)

KEY_HEX = "11" * 32
OTHER_KEY_HEX = "22" * 32
PLAINTEXT = '{"api_key":"super-secret-token","base_url":"https://ttn"}'


def _key(raw: str = KEY_HEX) -> bytes:
    return load_secret_encryption_key(raw)


def test_roundtrip_recovers_plaintext() -> None:
    blob = encrypt_secret(PLAINTEXT, _key())

    assert decrypt_secret(blob, _key()) == PLAINTEXT


def test_ciphertext_never_contains_plaintext() -> None:
    blob = encrypt_secret(PLAINTEXT, _key())

    assert "super-secret-token" not in blob
    assert PLAINTEXT not in blob


def test_envelope_format_v1() -> None:
    blob = encrypt_secret(PLAINTEXT, _key())

    parts = blob.split("|")
    assert len(parts) == 4
    assert parts[0] == "v1"
    assert len(parts[1]) == 8
    assert parts[2]
    assert parts[3]
    # nonce e ciphertext são base64url sem padding.
    assert "=" not in parts[2]
    assert "=" not in parts[3]
    base64.urlsafe_b64decode(parts[2] + "=" * (-len(parts[2]) % 4))


def test_wrong_key_raises() -> None:
    blob = encrypt_secret(PLAINTEXT, _key())

    with pytest.raises(SecretEncryptionError, match="wrong key"):
        decrypt_secret(blob, _key(OTHER_KEY_HEX))


def test_unsupported_version_raises() -> None:
    blob = encrypt_secret(PLAINTEXT, _key())
    parts = blob.split("|")
    parts[0] = "v2"

    with pytest.raises(SecretEncryptionError, match="unsupported"):
        decrypt_secret("|".join(parts), _key())


def test_corrupted_ciphertext_raises() -> None:
    blob = encrypt_secret(PLAINTEXT, _key())
    parts = blob.split("|")
    parts[3] = base64.urlsafe_b64encode(b"corrupted").rstrip(b"=").decode()

    with pytest.raises(SecretEncryptionError, match="corrupted"):
        decrypt_secret("|".join(parts), _key())


def test_load_key_rejects_empty_and_short() -> None:
    with pytest.raises(SecretEncryptionError):
        load_secret_encryption_key("")
    with pytest.raises(SecretEncryptionError):
        load_secret_encryption_key("short")


def test_load_key_accepts_base64_and_passphrase() -> None:
    raw = base64.b64encode(b"a" * 32).decode()
    assert len(load_secret_encryption_key(raw)) == 32
    # Valores de ambiente com >= 32 chars (padrão do repo) derivam 32 bytes.
    assert len(load_secret_encryption_key("t" * 40)) == 32


def test_ingest_token_roundtrip() -> None:
    token = generate_ingest_token()
    digest = hash_ingest_token(token, "pepper")

    assert token.startswith(INGEST_TOKEN_PREFIX)
    assert verify_ingest_token(token, digest, "pepper")
    assert not verify_ingest_token(token, digest, "other-pepper")
    assert not verify_ingest_token("linx_ingest_wrong", digest, "pepper")


def test_ingest_token_hash_is_irreversible() -> None:
    token = generate_ingest_token()
    digest = hash_ingest_token(token, "pepper")

    assert isinstance(digest, bytes)
    assert len(digest) == 32
    assert token.encode("utf-8") not in digest
