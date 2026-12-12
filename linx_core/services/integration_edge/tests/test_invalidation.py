import asyncio

import httpx
from linx_shared.api_keys import generate_api_key, key_prefix_from_key

from integration_edge.auth import authenticate, invalidate
from integration_edge.cache import CredentialCache


def _run(coro):
    return asyncio.run(coro)


def test_revoke_clears_cache(redis_client):
    key = generate_api_key()
    prefix = key_prefix_from_key(key)
    cache = CredentialCache(client=redis_client)
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(
            200,
            json={
                "credential_id": "11111111-1111-1111-1111-111111111111",
                "application_id": "22222222-2222-2222-2222-222222222222",
                "scopes": [],
                "expires_at": None,
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        _run(authenticate(f"Bearer {key}", cache=cache, client=client))
        assert cache.get(prefix) is not None

        invalidate(prefix, cache=cache)
        assert cache.get(prefix) is None

        _run(authenticate(f"Bearer {key}", cache=cache, client=client))
    finally:
        _run(client.aclose())

    # A segunda autenticação voltou a consultar o control_api.
    assert len(calls) == 2
