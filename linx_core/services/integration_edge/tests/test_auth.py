import asyncio

import httpx
import pytest
from fastapi import HTTPException
from linx_shared.api_keys import generate_api_key, key_prefix_from_key

from integration_edge.auth import authenticate
from integration_edge.cache import CredentialCache


def _run(coro):
    return asyncio.run(coro)


def _mock_client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _credential() -> dict:
    return {
        "credential_id": "11111111-1111-1111-1111-111111111111",
        "application_id": "22222222-2222-2222-2222-222222222222",
        "scopes": ["apps:read"],
        "expires_at": None,
    }


def _validate_ok(calls, credential=None):
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json=credential or _credential())

    return handler


@pytest.mark.parametrize(
    "header",
    [
        None,
        "",
        "Bearer",
        "Bearer ",
        "Basic abc",
        "Bearer abc",
        "Bearer linx_test_abcdefgh",
        "Bearer linx_live_short",
    ],
)
def test_missing_or_malformed_401(header):
    with pytest.raises(HTTPException) as exc:
        _run(authenticate(header))
    assert exc.value.status_code == 401


def test_unknown_prefix_401(redis_client):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(401, json={"detail": "Invalid API key"})

    key = generate_api_key()
    client = _mock_client(handler)
    try:
        with pytest.raises(HTTPException) as exc:
            _run(authenticate(f"Bearer {key}", client=client))
    finally:
        _run(client.aclose())

    assert exc.value.status_code == 401
    assert len(calls) == 1
    assert "X-Edge-Service-Token" not in calls[0].headers
    assert calls[0].headers["X-Linx-Edge-Signature"]
    assert calls[0].headers["X-Linx-Edge-Timestamp"]
    assert key.encode() in calls[0].content


def test_cache_hit_no_control_call(redis_client):
    key = generate_api_key()
    cache = CredentialCache(client=redis_client)
    cache.set(key_prefix_from_key(key), _credential())
    calls = []

    client = _mock_client(_validate_ok(calls))
    try:
        result = _run(
            authenticate(f"Bearer {key}", cache=cache, client=client)
        )
    finally:
        _run(client.aclose())

    assert result["credential_id"] == _credential()["credential_id"]
    assert calls == []


def test_cache_miss_calls_control_and_populates(redis_client):
    key = generate_api_key()
    cache = CredentialCache(client=redis_client)
    calls = []
    client = _mock_client(_validate_ok(calls))
    try:
        _run(authenticate(f"Bearer {key}", cache=cache, client=client))
        _run(authenticate(f"Bearer {key}", cache=cache, client=client))
    finally:
        _run(client.aclose())

    assert len(calls) == 1
    assert cache.get(key_prefix_from_key(key)) is not None


def test_expired_cached_credential_is_not_used(redis_client):
    key = generate_api_key()
    cache = CredentialCache(client=redis_client)
    expired = _credential()
    expired["expires_at"] = "2000-01-01T00:00:00+00:00"
    cache.set(key_prefix_from_key(key), expired)
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(401, json={"detail": "Invalid API key"})

    client = _mock_client(handler)
    try:
        with pytest.raises(HTTPException) as exc:
            _run(authenticate(f"Bearer {key}", cache=cache, client=client))
    finally:
        _run(client.aclose())

    assert exc.value.status_code == 401
    assert len(calls) == 1


def test_control_unavailable_503(redis_client):
    key = generate_api_key()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"detail": "unavailable"})

    client = _mock_client(handler)
    try:
        with pytest.raises(HTTPException) as exc:
            _run(authenticate(f"Bearer {key}", client=client))
    finally:
        _run(client.aclose())

    assert exc.value.status_code == 503


def test_key_never_stored_in_cache(redis_client):
    key = generate_api_key()
    cache = CredentialCache(client=redis_client)
    client = _mock_client(_validate_ok([]))
    try:
        _run(authenticate(f"Bearer {key}", cache=cache, client=client))
    finally:
        _run(client.aclose())

    raw = redis_client.get(f"ext:cred:{key_prefix_from_key(key)}")
    assert raw is not None
    assert key not in raw
