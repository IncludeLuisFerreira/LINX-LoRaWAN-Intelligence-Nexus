"""Testes do endpoint externo autenticado do telemetry_edge do tenant."""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone

import httpx

from telemetry_edge.config import settings
from telemetry_edge.credential_cache import CredentialCache
from telemetry_edge.main import create_app

APP_A = "app-a"
APP_B = "app-b"
ACTIVE_TOKEN = "linx_brd_active_token"


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _credential_payload(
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


def _row(
    app_id: str = APP_A,
    dev_eui: str = "aabbcc",
    hour: int = 12,
    event_type: str = "up",
) -> dict:
    return {
        "time": datetime(2026, 12, 12, hour, 0, tzinfo=timezone.utc),
        "app_id": app_id,
        "dev_eui": dev_eui,
        "event_type": event_type,
        "payload": {"temperature": 21.5},
        "rssi": -40,
        "snr": 8.5,
    }


class FakeStore:
    def __init__(
        self,
        rows: list[dict] | None = None,
        *,
        error: Exception | None = None,
    ) -> None:
        self.rows = rows or []
        self.error = error
        self.calls: list[dict] = []

    async def query(
        self,
        app_id: str,
        *,
        dev_eui: str | None = None,
        from_: str | None = None,
        to: str | None = None,
        limit: int = 100,
        before: str | None = None,
    ) -> list[dict]:
        self.calls.append(
            {
                "app_id": app_id,
                "dev_eui": dev_eui,
                "from_": from_,
                "to": to,
                "limit": limit,
                "before": before,
            }
        )
        if self.error is not None:
            raise self.error
        result = [
            row
            for row in self.rows
            if row["app_id"] == app_id
            and (dev_eui is None or row["dev_eui"] == dev_eui)
        ]
        result.sort(
            key=lambda row: (row["time"], row["dev_eui"], row["event_type"]),
            reverse=True,
        )
        return result[:limit]


async def _make_app(
    payload: dict | None = None,
    *,
    rows: list[dict] | None = None,
    store_error: Exception | None = None,
    with_cache: bool = True,
    with_store: bool = True,
):
    app = create_app(with_lifespan=False)
    store = FakeStore(rows, error=store_error) if with_store else None
    app.state.store = store
    if with_cache:
        client = httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda request: httpx.Response(
                    200, json=payload or _credential_payload()
                )
            )
        )
        cache = CredentialCache(settings, client=client)
        await cache.refresh()
        await client.aclose()
        app.state.credential_cache = cache
    return app, store


def _bearer(token: str = ACTIVE_TOKEN) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _get(app, params=None, headers=None) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://test"
    ) as client:
        return await client.get(
            "/api/v1/ext/v1/telemetry",
            params=params or {},
            headers=headers,
        )


async def test_valid_token_returns_items_and_next_cursor_filtered_by_dev_eui():
    rows = [
        _row(APP_A, "aabbcc", 12),
        _row(APP_A, "aabbcc", 11),
        _row(APP_A, "deadbeef", 10),
        _row(APP_B, "aabbcc", 13),
    ]
    app, store = await _make_app(rows=rows)
    response = await _get(
        app,
        params={
            "dev_eui": "aabbcc",
            "from": "2026-12-12T00:00:00+00:00",
            "to": "2026-12-12T23:59:59+00:00",
            "limit": 2,
            "before": "2026-12-12T13:00:00+00:00|aabbcc|up",
        },
        headers=_bearer(),
    )

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"items", "next_cursor"}
    assert [item["dev_eui"] for item in body["items"]] == [
        "aabbcc",
        "aabbcc",
    ]
    assert [item["timestamp"] for item in body["items"]] == [
        "2026-12-12T12:00:00+00:00",
        "2026-12-12T11:00:00+00:00",
    ]
    assert all(item["app_id"] == APP_A for item in body["items"])
    assert body["next_cursor"] == "2026-12-12T11:00:00+00:00|aabbcc|up"
    assert store.calls == [
        {
            "app_id": APP_A,
            "dev_eui": "aabbcc",
            "from_": "2026-12-12T00:00:00+00:00",
            "to": "2026-12-12T23:59:59+00:00",
            "limit": 2,
            "before": "2026-12-12T13:00:00+00:00|aabbcc|up",
        }
    ]


async def test_missing_malformed_invalid_and_revoked_tokens_are_401():
    rows = [_row()]
    app, store = await _make_app(rows=rows)

    for headers in (
        None,
        {"Authorization": "Basic abc"},
        {"Authorization": "Bearer "},
        _bearer("linx_brd_wrong"),
    ):
        response = await _get(app, headers=headers)
        assert response.status_code == 401

    revoked_app, revoked_store = await _make_app(
        _credential_payload(enabled=True, token_hash=None, token_prefix=None),
        rows=rows,
    )
    response = await _get(revoked_app, headers=_bearer())
    assert response.status_code == 401

    uncached_app, uncached_store = await _make_app(rows=rows, with_cache=False)
    response = await _get(uncached_app, headers=_bearer())
    assert response.status_code == 401

    assert store.calls == []
    assert revoked_store.calls == []
    assert uncached_store.calls == []


async def test_disabled_integration_is_403_and_never_queries_store():
    app, store = await _make_app(
        _credential_payload(enabled=False, token_hash=None, token_prefix=None),
        rows=[_row()],
    )
    response = await _get(app, headers=_bearer())

    assert response.status_code == 403
    assert store.calls == []


async def test_invalid_cursor_and_params_are_422():
    app, store = await _make_app(rows=[_row()])
    invalid_queries = [
        {"before": "not-a-cursor"},
        {"before": "2026-12-12T12:00:00+00:00|aabbcc"},
        {"from": "not-a-date"},
        {"to": "not-a-date"},
        {"limit": 0},
        {"limit": 1001},
    ]
    for params in invalid_queries:
        response = await _get(app, params=params, headers=_bearer())
        assert response.status_code == 422, params

    assert store.calls == []


async def test_store_unavailable_is_503():
    app, _ = await _make_app(rows=[_row()], with_store=False)
    response = await _get(app, headers=_bearer())
    assert response.status_code == 503

    failing_app, _ = await _make_app(
        rows=[_row()], store_error=ConnectionError("db down")
    )
    response = await _get(failing_app, headers=_bearer())
    assert response.status_code == 503


async def test_unknown_dev_eui_and_other_app_never_returns_other_app_data():
    rows = [
        _row(APP_A, "aabbcc", 12),
        _row(APP_B, "deadbeef", 13),
    ]
    app, store = await _make_app(rows=rows)

    unknown = await _get(
        app,
        params={"dev_eui": "does-not-exist", "app_id": APP_B},
        headers=_bearer(),
    )
    assert unknown.status_code == 200
    assert unknown.json() == {"items": [], "next_cursor": None}
    assert store.calls[0]["app_id"] == APP_A

    all_devices = await _get(app, headers=_bearer())
    assert all_devices.status_code == 200
    body = all_devices.json()
    assert [item["dev_eui"] for item in body["items"]] == ["aabbcc"]
    assert all(item["app_id"] == APP_A for item in body["items"])
    assert store.calls[1]["app_id"] == APP_A
    assert store.calls[1]["limit"] == 100


async def test_limit_bounds_and_default():
    rows = [_row(hour=hour) for hour in range(10, 13)]
    app, store = await _make_app(rows=rows)

    default = await _get(app, headers=_bearer())
    assert default.status_code == 200
    assert store.calls[-1]["limit"] == 100

    maximum = await _get(app, params={"limit": 1000}, headers=_bearer())
    assert maximum.status_code == 200
    assert store.calls[-1]["limit"] == 1000
