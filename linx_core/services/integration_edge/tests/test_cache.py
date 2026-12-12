import json

import pytest

from integration_edge.cache import CREDENTIAL_CACHE_KEY, CredentialCache


def test_get_missing_returns_none(redis_client):
    cache = CredentialCache(client=redis_client)
    assert cache.get("linx_live_abcdefgh") is None


def test_set_then_get_roundtrip(redis_client):
    cache = CredentialCache(client=redis_client)
    credential = {
        "credential_id": "c1",
        "application_id": "a1",
        "scopes": ["apps:read"],
        "expires_at": None,
    }
    cache.set("linx_live_abcdefgh", credential)
    assert cache.get("linx_live_abcdefgh") == credential


def test_set_uses_configured_ttl(redis_client):
    cache = CredentialCache(client=redis_client, ttl_seconds=30)
    cache.set("linx_live_abcdefgh", {"credential_id": "c1"})
    key = CREDENTIAL_CACHE_KEY.format(prefix="linx_live_abcdefgh")
    ttl = redis_client.ttl(key)
    assert 0 < ttl <= 30


def test_invalidate_removes_entry(redis_client):
    cache = CredentialCache(client=redis_client)
    cache.set("linx_live_abcdefgh", {"credential_id": "c1"})
    cache.invalidate("linx_live_abcdefgh")
    assert cache.get("linx_live_abcdefgh") is None


def test_malformed_entry_is_discarded(redis_client):
    cache = CredentialCache(client=redis_client)
    key = CREDENTIAL_CACHE_KEY.format(prefix="linx_live_abcdefgh")
    redis_client.set(key, "not-json")
    assert cache.get("linx_live_abcdefgh") is None
    assert redis_client.get(key) is None


def test_entry_is_json_serializable(redis_client):
    cache = CredentialCache(client=redis_client)
    cache.set("linx_live_abcdefgh", {"credential_id": "c1"})
    key = CREDENTIAL_CACHE_KEY.format(prefix="linx_live_abcdefgh")
    assert json.loads(redis_client.get(key)) == {"credential_id": "c1"}
