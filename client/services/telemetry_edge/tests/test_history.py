"""Testes da consulta histórica do telemetry_edge do tenant."""

from __future__ import annotations

from datetime import datetime, timezone

import httpx
import pytest

from telemetry_edge.main import create_app
from tests.tokens import token_for

APP_A = "app-a"
APP_B = "app-b"


def _row(app_id: str, dev_eui: str = "aabbcc", hour: int = 12) -> dict:
    return {
        "time": datetime(2026, 12, 12, hour, 0, tzinfo=timezone.utc),
        "app_id": app_id,
        "dev_eui": dev_eui,
        "event_type": "up",
        "payload": {"temperature": 21.5},
        "rssi": -40,
        "snr": 8.5,
    }


class FakeStore:
    def __init__(self, rows=None):
        self.rows = rows or []
        self.calls: list[dict] = []

    async def query(self, app_id: str, **kwargs):
        self.calls.append({"app_id": app_id, **kwargs})
        return list(self.rows)


def _headers(app_id: str = APP_A) -> dict[str, str]:
    return {
        "X-Edge-Service-Token": token_for(app_id),
        "X-Linx-App-Id": app_id,
    }


@pytest.fixture
def app():
    application = create_app(with_lifespan=False)
    application.state.store = FakeStore([_row(APP_A)])
    return application


async def test_history_returns_page(app):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://test"
    ) as client:
        response = await client.get(
            f"/internal/v1/apps/{APP_A}/telemetry",
            headers=_headers(),
            params={
                "from": "2026-12-12T00:00:00+00:00",
                "to": "2026-12-12T23:59:59+00:00",
                "limit": 10,
            },
        )

    assert response.status_code == 200
    payload = response.json()
    assert len(payload["items"]) == 1
    item = payload["items"][0]
    assert item["dev_eui"] == "aabbcc"
    assert item["app_id"] == APP_A
    assert item["payload"] == {"temperature": 21.5}
    assert payload["has_more"] is False
    assert payload["next_before"] == ("2026-12-12T12:00:00+00:00|aabbcc|up")


async def test_device_history_passes_dev_eui_and_path_app(app):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://test"
    ) as client:
        response = await client.get(
            f"/internal/v1/apps/{APP_A}/devices/aabbcc/telemetry",
            headers=_headers(),
        )

    assert response.status_code == 200
    assert app.state.store.calls == [
        {
            "app_id": APP_A,
            "dev_eui": "aabbcc",
            "from_": None,
            "to": None,
            "limit": 100,
            "before": None,
        }
    ]


async def test_history_returns_404_for_app_divergent_from_header(app):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://test"
    ) as client:
        mismatch = await client.get(
            f"/internal/v1/apps/{APP_A}/telemetry",
            headers=_headers(APP_B),
        )

    assert mismatch.status_code == 404
    assert app.state.store.calls == []


async def test_history_rejects_other_app_even_with_matching_header(app):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://test"
    ) as client:
        response = await client.get(
            f"/internal/v1/apps/{APP_B}/telemetry",
            headers=_headers(APP_B),
        )

    assert response.status_code == 404
    assert app.state.store.calls == []


async def test_limit_clamped_100(app):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://test"
    ) as client:
        response = await client.get(
            f"/internal/v1/apps/{APP_A}/telemetry",
            headers=_headers(),
            params={"limit": 500},
        )
        response_zero = await client.get(
            f"/internal/v1/apps/{APP_A}/telemetry",
            headers=_headers(),
            params={"limit": 0},
        )

    assert response.status_code == 200
    assert app.state.store.calls[0]["limit"] == 100
    assert response_zero.status_code == 200
    assert app.state.store.calls[1]["limit"] == 1


async def test_before_cursor_forwarded(app):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://test"
    ) as client:
        response = await client.get(
            f"/internal/v1/apps/{APP_A}/telemetry",
            headers=_headers(),
            params={"before": "2026-12-12T12:00:00+00:00|aabbcc|up"},
        )

    assert response.status_code == 200
    assert app.state.store.calls[0]["before"] == (
        "2026-12-12T12:00:00+00:00|aabbcc|up"
    )


async def test_invalid_timestamp_is_400(app):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://test"
    ) as client:
        response = await client.get(
            f"/internal/v1/apps/{APP_A}/telemetry",
            headers=_headers(),
            params={"from": "not-a-date"},
        )

    assert response.status_code == 400
    assert app.state.store.calls == []
