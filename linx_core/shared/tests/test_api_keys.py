import hmac

import pytest

from linx_shared.api_keys import (
    SCOPE_ALLOWLIST,
    generate_api_key,
    hash_api_key,
    key_prefix_from_key,
    validate_scopes,
    verify_api_key,
)

KEY_PREFIX = "linx_live_"
PEPPER = "test-pepper"


def test_generate_has_prefix_and_length() -> None:
    key = generate_api_key()

    assert key.startswith(KEY_PREFIX)
    assert len(key) == len(KEY_PREFIX) + 43


def test_prefix_is_18_chars() -> None:
    key = generate_api_key()
    prefix = key_prefix_from_key(key)

    assert len(prefix) == 18
    assert prefix == KEY_PREFIX + key[10:18]


def test_hash_deterministic() -> None:
    key = generate_api_key()

    first = hash_api_key(key, PEPPER)
    second = hash_api_key(key, PEPPER)

    assert isinstance(first, bytes)
    assert len(first) == 32
    assert first == second


def test_different_pepper_different_hash() -> None:
    key = generate_api_key()

    assert hash_api_key(key, PEPPER) != hash_api_key(key, "other-pepper")


def test_hash_rejects_unsupported_version() -> None:
    key = generate_api_key()

    with pytest.raises(ValueError, match="unsupported"):
        hash_api_key(key, PEPPER, version=2)


def test_verify_constant_time_true_false(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key = generate_api_key()
    key_hash = hash_api_key(key, PEPPER)
    calls: list[tuple[bytes, bytes]] = []
    real_compare_digest = hmac.compare_digest

    def spy_compare_digest(first: bytes, second: bytes) -> bool:
        calls.append((first, second))
        return real_compare_digest(first, second)

    monkeypatch.setattr(
        "linx_shared.api_keys.hmac.compare_digest", spy_compare_digest
    )

    assert verify_api_key(key, key_hash, PEPPER) is True
    assert verify_api_key(generate_api_key(), key_hash, PEPPER) is False
    assert verify_api_key(key, key_hash, "other-pepper") is False
    assert len(calls) == 3


def test_scope_allowlist_is_exact() -> None:
    assert SCOPE_ALLOWLIST == frozenset(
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


def test_validate_scopes_accepts_allowlist() -> None:
    validate_scopes(sorted(SCOPE_ALLOWLIST))


def test_validate_scopes_rejects_unknown() -> None:
    with pytest.raises(ValueError, match="unknown scope"):
        validate_scopes(["apps:read", "apps:write"])
