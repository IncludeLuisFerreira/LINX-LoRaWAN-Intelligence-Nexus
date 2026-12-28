"""Testes de ticket de stream e resume do telemetry_edge do tenant.

A emissão do ticket usa HTTP (resposta finita). O SSE é exercitado pelo
handler/gerador porque o ``ASGITransport`` do httpx bufferiza o corpo até o
app terminar — incompatível com stream infinito.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import httpx
import jwt
import pytest
from fastapi import HTTPException
from starlette.requests import Request

from telemetry_edge import stream as stream_module
from telemetry_edge.auth import require_stream_access
from telemetry_edge.config import settings
from telemetry_edge.fanout import StreamEvent
from telemetry_edge.main import create_app
from telemetry_edge.store import _parse_cursor
from tests.tokens import token_for

APP_A = "app-a"
APP_B = "app-b"
TICKET_SECRET = "test-stream-ticket-secret"


class FakeFanout:
    def __init__(self):
        self.subscribed: list[str] = []

    async def last_entry(self, app_id: str):
        return None

    async def entry_by_id(self, app_id: str, stream_id: str):
        return None

    async def oldest_entry(self, app_id: str):
        return None

    def subscribe(self, app_id: str, *, after_id: str | None = None):
        self.subscribed.append(app_id)

        async def generator():
            await asyncio.Event().wait()
            yield StreamEvent(
                stream_id="1-0",
                app_id=app_id,
                item=None,  # type: ignore[arg-type]
                cursor="",
            )  # pragma: no cover

        return generator()


class FakeStore:
    def __init__(self, rows=None):
        self.rows = rows or []
        self.calls: list[dict] = []

    async def query_ascending(
        self,
        app_id: str,
        *,
        after: str | None = None,
        until: str | None = None,
        limit: int = 100,
    ):
        self.calls.append(
            {
                "app_id": app_id,
                "after": after,
                "until": until,
                "limit": limit,
            }
        )
        after_ts, after_dev, after_event = _parse_cursor(after)
        until_ts, until_dev, until_event = _parse_cursor(until)
        matched = []
        for row in self.rows:
            if row["app_id"] != app_id:
                continue
            row_time = row["time"]
            if after_ts is not None:
                if row_time < after_ts:
                    continue
                if row_time == after_ts:
                    if after_dev is None or after_event is None:
                        continue
                    if (row["dev_eui"], row["event_type"]) <= (
                        after_dev,
                        after_event,
                    ):
                        continue
            if until_ts is not None:
                if row_time > until_ts:
                    continue
                if row_time == until_ts and until_dev is not None:
                    if (row["dev_eui"], row["event_type"]) > (
                        until_dev,
                        until_event,
                    ):
                        continue
            matched.append(row)
        matched.sort(
            key=lambda row: (
                row["time"],
                row["dev_eui"],
                row["event_type"],
            )
        )
        return matched[:limit]


async def _validator(key: str):
    if key != "linx_live_valid":
        return None
    return {
        "credential_id": "cred-1",
        "application_id": APP_A,
        "scopes": ["telemetry:read"],
        "expires_at": None,
    }


def _request(app, *, headers=None, query_string: bytes = b"") -> Request:
    raw_headers = [
        (name.lower().encode(), value.encode())
        for name, value in (headers or {}).items()
    ]
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": f"/internal/v1/apps/{APP_A}/stream",
        "raw_path": b"/",
        "query_string": query_string,
        "root_path": "",
        "headers": raw_headers,
        "client": ("1.2.3.4", 1234),
        "server": ("testserver", 80),
        "app": app,
    }

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    return Request(scope, receive)


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setattr(settings, "stream_heartbeat_seconds", 0.05)
    application = create_app(with_lifespan=False)
    application.state.fanout = FakeFanout()
    application.state.store = FakeStore()
    application.state.credential_validator = _validator
    return application


async def _issue_ticket(client: httpx.AsyncClient, app_id: str = APP_A):
    return await client.post(
        f"/internal/v1/apps/{app_id}/stream/tickets",
        headers={"Authorization": "Bearer linx_live_valid"},
    )


async def test_ticket_issued_with_app_scope(app):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://test"
    ) as client:
        response = await _issue_ticket(client)

    assert response.status_code == 200
    payload = response.json()
    assert set(payload) == {"ticket", "expires_in"}
    claims = jwt.decode(payload["ticket"], TICKET_SECRET, algorithms=["HS256"])
    assert claims["type"] == "stream"
    assert claims["app_id"] == APP_A
    assert payload["expires_in"] > 0


async def test_stream_accepts_ticket(app):
    ticket, _ = stream_module.issue_stream_ticket(APP_A)
    request = _request(app, query_string=f"ticket={ticket}".encode())
    principal = await require_stream_access(request, APP_A, ticket)
    response = await stream_module.stream(
        APP_A, request, principal=principal, last_event_id=None
    )
    chunk = await asyncio.wait_for(anext(response.body_iterator), timeout=2.0)
    await response.body_iterator.aclose()

    assert principal.via == "ticket"
    assert chunk == ": ping\n\n"
    assert app.state.fanout.subscribed == [APP_A]


async def test_ticket_for_other_app_is_404(app):
    ticket, _ = stream_module.issue_stream_ticket(APP_A)
    with pytest.raises(HTTPException) as exc:
        await require_stream_access(_request(app), APP_B, ticket)
    assert exc.value.status_code == 404


async def test_key_never_in_query_string(app):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://test"
    ) as client:
        response = await _issue_ticket(client)
        ticket = response.json()["ticket"]
        # A API key crua nunca é aceita como ticket na query string.
        rejected = await client.get(
            f"/internal/v1/apps/{APP_A}/stream",
            params={"ticket": "linx_live_valid"},
        )

    assert "linx_live_valid" not in ticket
    assert ticket != "linx_live_valid"
    assert rejected.status_code == 401


async def test_resume_by_last_event_id(app):
    app.state.store = FakeStore(
        rows=[
            {
                "time": datetime(2026, 12, 12, 12, 2, tzinfo=timezone.utc),
                "app_id": APP_A,
                "dev_eui": "bb",
                "event_type": "up",
                "payload": {"n": 2},
                "rssi": None,
                "snr": None,
            },
            {
                "time": datetime(2026, 12, 12, 12, 1, tzinfo=timezone.utc),
                "app_id": APP_A,
                "dev_eui": "aa",
                "event_type": "up",
                "payload": {"n": 1},
                "rssi": None,
                "snr": None,
            },
            {
                # Anterior ao cursor: deve ser descartado no replay.
                "time": datetime(2026, 12, 12, 11, 59, tzinfo=timezone.utc),
                "app_id": APP_A,
                "dev_eui": "aa",
                "event_type": "up",
                "payload": {"n": 0},
                "rssi": None,
                "snr": None,
            },
        ]
    )
    request = _request(
        app,
        headers={
            "X-Edge-Service-Token": token_for(APP_A),
            "X-Linx-App-Id": APP_A,
        },
    )
    principal = await require_stream_access(request, APP_A, None)
    response = await stream_module.stream(
        APP_A,
        request,
        principal=principal,
        last_event_id="2026-12-12T12:00:00+00:00|aa|up",
    )
    first = await asyncio.wait_for(anext(response.body_iterator), timeout=2.0)
    second = await asyncio.wait_for(anext(response.body_iterator), timeout=2.0)
    await response.body_iterator.aclose()

    call = app.state.store.calls[0]
    assert call["app_id"] == APP_A
    assert call["after"] == "2026-12-12T12:00:00+00:00|aa|up"
    assert call["until"] is None
    assert '"n":1' in first
    assert '"n":2' in second
    assert '"n":0' not in first + second


async def test_invalid_last_event_id_returns_400(app):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://test"
    ) as client:
        response = await client.get(
            f"/internal/v1/apps/{APP_A}/stream",
            headers={
                "X-Edge-Service-Token": token_for(APP_A),
                "X-Linx-App-Id": APP_A,
                "Last-Event-ID": "not-a-valid-cursor",
            },
        )

    assert response.status_code == 400
