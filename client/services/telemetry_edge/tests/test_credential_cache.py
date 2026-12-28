"""Testes do cache local da credencial de leitura externa do tenant."""

from __future__ import annotations

import asyncio
import hashlib

import httpx

from telemetry_edge.config import settings
from telemetry_edge.credential_cache import CredentialCache
from tests.tokens import token_for

ACTIVE_TOKEN = "linx_brd_active_token"
ROTATED_TOKEN = "linx_brd_rotated_token"


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _payload(
    *,
    enabled: bool = True,
    token_hash: str | None = _hash(ACTIVE_TOKEN),
    token_prefix: str | None = "linx_brd",
) -> dict:
    return {
        "enabled": enabled,
        "token_hash": token_hash,
        "token_prefix": token_prefix,
    }


class FakeClock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _make_cache(
    handler,
    *,
    clock: FakeClock | None = None,
    ttl: float = 30.0,
    retry: float = 1.0,
) -> tuple[CredentialCache, httpx.AsyncClient, FakeClock]:
    fake_clock = clock or FakeClock()
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    cache = CredentialCache(
        settings,
        client=client,
        clock=fake_clock,
        ttl_seconds=ttl,
        retry_seconds=retry,
    )
    return cache, client, fake_clock


async def test_refresh_calls_control_api_contract_and_accepts_active_hash():
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=_payload())

    cache, client, _ = _make_cache(handler)
    try:
        assert await cache.refresh() is True
        assert cache.is_authorized(ACTIVE_TOKEN) == (200, None)
        assert cache.is_authorized("linx_brd_wrong")[0] == 401
    finally:
        await client.aclose()

    assert len(requests) == 1
    request = requests[0]
    assert request.method == "GET"
    assert request.url.path == (
        "/internal/v1/applications/app-a/telemetry-read-credential"
    )
    assert request.headers["x-edge-service-token"] == token_for("app-a")
    assert request.headers["x-linx-app-id"] == "app-a"


async def test_rotation_rejects_previous_token_and_accepts_new_one():
    payloads = [
        _payload(),
        _payload(token_hash=_hash(ROTATED_TOKEN)),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payloads.pop(0))

    cache, client, clock = _make_cache(handler)
    try:
        await cache.refresh()
        assert cache.is_authorized(ACTIVE_TOKEN)[0] == 200
        clock.advance(30.0)
        await cache.refresh()
        assert cache.is_authorized(ACTIVE_TOKEN)[0] == 401
        assert cache.is_authorized(ROTATED_TOKEN)[0] == 200
    finally:
        await client.aclose()


async def test_revoked_credential_without_hash_is_401():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=_payload(enabled=True, token_hash=None, token_prefix=None),
        )

    cache, client, _ = _make_cache(handler)
    try:
        await cache.refresh()
        assert cache.is_authorized(ACTIVE_TOKEN)[0] == 401
    finally:
        await client.aclose()


async def test_disabled_integration_is_403():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=_payload(enabled=False, token_hash=None, token_prefix=None),
        )

    cache, client, _ = _make_cache(handler)
    try:
        await cache.refresh()
        assert cache.is_authorized(ACTIVE_TOKEN)[0] == 403
    finally:
        await client.aclose()


async def test_refresh_error_keeps_last_state_and_fails_closed_initially():
    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        if calls["count"] == 1:
            return httpx.Response(200, json=_payload())
        return httpx.Response(503, json={"detail": "unavailable"})

    cache, client, clock = _make_cache(handler)
    try:
        assert await cache.refresh() is True
        clock.advance(30.0)
        assert await cache.refresh() is False
        assert cache.is_authorized(ACTIVE_TOKEN)[0] == 200
    finally:
        await client.aclose()

    def failing_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    empty_cache, empty_client, _ = _make_cache(failing_handler)
    try:
        assert await empty_cache.refresh() is False
        assert empty_cache.is_authorized(ACTIVE_TOKEN)[0] == 401
    finally:
        await empty_client.aclose()


async def test_ttl_expires_with_fake_clock_and_validation_is_local():
    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        payload = (
            _payload()
            if calls["count"] == 1
            else _payload(token_hash=_hash(ROTATED_TOKEN))
        )
        return httpx.Response(200, json=payload)

    cache, client, clock = _make_cache(handler)
    try:
        await cache.refresh()
        await cache.refresh()
        assert calls["count"] == 1
        for _ in range(5):
            assert cache.is_authorized(ACTIVE_TOKEN)[0] == 200
        assert calls["count"] == 1

        clock.advance(29.9)
        await cache.refresh()
        assert calls["count"] == 1

        clock.advance(0.2)
        await cache.refresh()
        assert calls["count"] == 2
        assert cache.is_authorized(ACTIVE_TOKEN)[0] == 401
        assert cache.is_authorized(ROTATED_TOKEN)[0] == 200
    finally:
        await client.aclose()


async def test_periodic_task_refreshes_and_cancels_cleanly():
    fetched = asyncio.Event()
    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        fetched.set()
        return httpx.Response(200, json=_payload())

    cache, client, _ = _make_cache(handler)
    task = asyncio.create_task(cache.run())
    try:
        await asyncio.wait_for(fetched.wait(), timeout=1.0)
        assert cache.is_authorized(ACTIVE_TOKEN)[0] == 200
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await client.aclose()

    assert calls["count"] >= 1
