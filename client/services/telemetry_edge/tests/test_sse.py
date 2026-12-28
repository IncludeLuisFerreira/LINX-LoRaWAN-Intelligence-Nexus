"""Testes do endpoint SSE do telemetry_edge do tenant.

O stream é testado pelo gerador e pelo handler (sem browser e sem
``ASGITransport``): o transport de teste do httpx bufferiza a resposta até o
app terminar, então não serve para um SSE infinito.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import jwt
import pytest
from fastapi import HTTPException
from starlette.requests import Request

from telemetry_edge import stream as stream_module
from telemetry_edge.auth import require_stream_access, verify_stream_ticket
from telemetry_edge.config import settings
from telemetry_edge.fanout import StreamEvent
from telemetry_edge.main import create_app
from telemetry_edge.models import TelemetryItem
from tests.tokens import token_for

APP_A = "app-a"
APP_B = "app-b"
TICKET_SECRET = "test-stream-ticket-secret"


def _item(dev_eui: str = "aabbcc", event_type: str = "up") -> TelemetryItem:
    return TelemetryItem(
        dev_eui=dev_eui,
        event_type=event_type,
        payload={"temperature": 21.0},
        timestamp=datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc),
        rssi=-41,
        snr=9.0,
    )


class FakeFanout:
    def __init__(self, items: list[TelemetryItem], *, block: bool = True):
        self._items = list(items)
        self._block = block
        self.subscribed: list[str] = []

    async def last_entry(self, app_id: str):
        return None

    async def entry_by_id(self, app_id: str, stream_id: str):
        return None

    async def oldest_entry(self, app_id: str):
        return None

    def subscribe(self, app_id: str, *, after_id: str | None = None):
        self.subscribed.append(app_id)
        start = 0 if after_id in (None, "0-0") else int(after_id.split("-")[0])

        async def generator():
            for index, item in enumerate(self._items, start=start):
                yield StreamEvent(
                    stream_id=f"1700000000000-{index}",
                    app_id=app_id,
                    item=item,
                    cursor=item.cursor,
                )
            if self._block:
                await asyncio.Event().wait()

        return generator()

    async def publish(self, app_id: str, item: TelemetryItem) -> str:
        raise AssertionError("o handler não deve publicar")


class FakeStore:
    def __init__(self, rows: list[dict] | None = None):
        self.rows = rows or []
        self.calls: list[dict] = []

    async def query(self, app_id: str, **kwargs):
        self.calls.append({"app_id": app_id, **kwargs})
        return list(self.rows)


async def _validator(key: str):
    if key != "linx_live_valid":
        return None
    return {
        "credential_id": "cred-1",
        "application_id": APP_A,
        "scopes": ["telemetry:read"],
        "expires_at": None,
    }


def _request(
    app,
    *,
    headers: dict[str, str] | None = None,
    query_string: bytes = b"",
) -> Request:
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
def app():
    application = create_app(with_lifespan=False)
    application.state.fanout = FakeFanout([_item()])
    application.state.store = FakeStore()
    application.state.credential_validator = _validator
    return application


def _edge_headers(app_id: str = APP_A) -> dict[str, str]:
    return {
        "X-Edge-Service-Token": token_for(app_id),
        "X-Linx-App-Id": app_id,
    }


async def _first_chunk(response, timeout: float = 2.0) -> str:
    return await asyncio.wait_for(
        anext(response.body_iterator), timeout=timeout
    )


async def test_stream_receives_app_events(app):
    request = _request(app, headers=_edge_headers())
    principal = await require_stream_access(request, APP_A, None)
    response = await stream_module.stream(
        APP_A, request, principal=principal, last_event_id=None
    )

    body = await _first_chunk(response)
    await response.body_iterator.aclose()

    assert response.status_code == 200
    assert response.media_type == "text/event-stream"
    assert response.headers["x-accel-buffering"] == "no"
    assert "event: up" in body
    assert '"dev_eui":"aabbcc"' in body
    assert "id: 1700000000000-0" in body
    assert '"cursor":"2026-12-12T12:00:00+00:00|aabbcc|up"' in body
    assert app.state.fanout.subscribed == [APP_A]


async def test_heartbeat_sent(app, monkeypatch):
    monkeypatch.setattr(settings, "stream_heartbeat_seconds", 0.05)
    app.state.fanout = FakeFanout([], block=True)

    generator = stream_module.event_stream(app.state.fanout, APP_A)
    chunk = await asyncio.wait_for(anext(generator), timeout=2.0)
    await generator.aclose()

    assert chunk == ": ping\n\n"


async def test_auth_bearer_and_ticket(app):
    bearer_request = _request(
        app, headers={"Authorization": "Bearer linx_live_valid"}
    )
    principal = await require_stream_access(bearer_request, APP_A, None)
    assert principal.via == "bearer"

    ticket, expires_in = stream_module.issue_stream_ticket(APP_A)
    assert expires_in > 0
    ticket_request = _request(app, query_string=f"ticket={ticket}".encode())
    ticket_principal = await require_stream_access(
        ticket_request, APP_A, ticket
    )
    assert ticket_principal.via == "ticket"

    anonymous = _request(app)
    with pytest.raises(HTTPException) as exc:
        await require_stream_access(anonymous, APP_A, None)
    assert exc.value.status_code == 401

    with pytest.raises(HTTPException) as invalid:
        await require_stream_access(_request(app), APP_A, "not-a-ticket")
    assert invalid.value.status_code == 401


async def test_ticket_is_scoped_and_short_lived():
    ticket, expires_in = stream_module.issue_stream_ticket(APP_A)
    payload = jwt.decode(ticket, TICKET_SECRET, algorithms=["HS256"])
    assert payload["type"] == "stream"
    assert payload["app_id"] == APP_A
    assert payload["exp"]
    assert expires_in > 0

    with pytest.raises(HTTPException) as exc:
        verify_stream_ticket(ticket, APP_B)
    assert exc.value.status_code == 404


async def test_stream_isolated_to_tenant_app(app):
    request = _request(app, headers=_edge_headers(APP_B))
    with pytest.raises(HTTPException) as exc:
        await require_stream_access(request, APP_B, None)

    assert exc.value.status_code == 404
    assert app.state.fanout.subscribed == []


async def test_edge_app_mismatch_is_404(app):
    request = _request(app, headers=_edge_headers(APP_B))
    with pytest.raises(HTTPException) as exc:
        await require_stream_access(request, APP_A, None)
    assert exc.value.status_code == 404
