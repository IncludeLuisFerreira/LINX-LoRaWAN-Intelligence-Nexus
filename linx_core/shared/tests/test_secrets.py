"""Testes dos helpers canônicos de chave/token (#375)."""

import pytest

from linx_shared.security.secrets import (
    KEY_PREFIX,
    app_service_token_matches,
    derive_app_service_token,
    generate_api_key,
    hash_api_key,
    parse_api_key_prefix,
    validate_scopes,
    verify_api_key,
)

PEPPER = "test-pepper"
APP_A = "3d7f1a8e-3f4b-4f0a-9b7c-2e1d9a8b7c6d"
APP_B = "8a2b4c6d-1e3f-4a5b-8c7d-9e0f1a2b3c4d"


def test_generate_api_key_format() -> None:
    key = generate_api_key()

    assert key.startswith(KEY_PREFIX)
    assert len(key) == len(KEY_PREFIX) + 43


def test_parse_api_key_prefix() -> None:
    key = generate_api_key()
    prefix = parse_api_key_prefix(key)

    assert len(prefix) == 18
    assert prefix == KEY_PREFIX + key.removeprefix(KEY_PREFIX)[:8]


def test_hash_and_verify_roundtrip() -> None:
    key = generate_api_key()
    key_hash = hash_api_key(key, PEPPER)

    assert isinstance(key_hash, bytes)
    assert len(key_hash) == 32
    assert verify_api_key(key, key_hash, PEPPER)


def test_verify_rejects_wrong_key() -> None:
    key = generate_api_key()
    key_hash = hash_api_key(key, PEPPER)

    assert not verify_api_key(generate_api_key(), key_hash, PEPPER)
    assert not verify_api_key(key, key_hash, "other-pepper")


def test_validate_scopes_rejects_unknown() -> None:
    validate_scopes(["apps:read"])

    with pytest.raises(ValueError, match="unknown scope"):
        validate_scopes(["apps:read", "apps:write"])


def test_derive_app_service_token_deterministic() -> None:
    first = derive_app_service_token(APP_A, PEPPER)

    assert first == derive_app_service_token(APP_A, PEPPER)
    assert first != derive_app_service_token(APP_B, PEPPER)
    assert first != derive_app_service_token(APP_A, "other-pepper")


def test_app_service_token_matches() -> None:
    token = derive_app_service_token(APP_A, PEPPER)

    assert app_service_token_matches(token, APP_A, PEPPER)
    assert not app_service_token_matches(token, APP_B, PEPPER)
    assert not app_service_token_matches("", APP_A, PEPPER)
