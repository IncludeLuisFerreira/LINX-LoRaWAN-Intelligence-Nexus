import asyncio

from fastapi import Request
from fastapi.testclient import TestClient
from helpers import (
    APP_A,
    FakeResponse,
    FakeUpstreamClient,
    new_key_and_credential,
)

from integration_edge.main import app
from integration_edge.proxy import proxy

SSE_HEADERS = {"content-type": "text/event-stream; charset=utf-8"}


def _make_request(path: str) -> Request:
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [(b"authorization", b"Bearer test")],
        "client": ("1.2.3.4", 1234),
        "server": ("testserver", 80),
    }

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    return Request(scope, receive)


def test_stream_not_buffered():
    """O proxy devolve o stream sem consumir nenhum chunk antecipadamente."""
    fake = FakeUpstreamClient(
        FakeResponse(
            status_code=200,
            headers=SSE_HEADERS,
            chunks=[b"id: 1\nevent: up\ndata: {}\n\n"],
        )
    )
    request = _make_request(f"/api/v1/ext/v1/apps/{APP_A}/stream")
    credential = {
        "credential_id": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        "application_id": APP_A,
        "scopes": ["telemetry:read"],
        "expires_at": None,
    }

    response = asyncio.run(
        proxy(
            request,
            credential,
            "telemetry_edge",
            streaming=True,
            client=fake,
        )
    )

    # Nada foi lido do upstream: passthrough puro, sem buffer.
    assert fake.response.started is False
    assert fake.stream_flags == [True]

    async def consume() -> bytes:
        return b"".join([chunk async for chunk in response.body_iterator])

    body = asyncio.run(consume())
    assert fake.response.started is True
    assert body == b"id: 1\nevent: up\ndata: {}\n\n"
    assert response.headers["x-accel-buffering"] == "no"
    assert response.headers["cache-control"] == "no-cache"


def test_stream_route_passthrough(redis_client):
    key, _ = new_key_and_credential(redis_client, scopes=["telemetry:read"])
    chunks = [b'id: 1\nevent: up\ndata: {"dev": "x"}\n\n', b": ping\n\n"]
    fake = FakeUpstreamClient(
        FakeResponse(status_code=200, headers=SSE_HEADERS, chunks=chunks)
    )
    app.state.http_client = fake
    try:
        with TestClient(app) as client:
            response = client.get(
                f"/api/v1/ext/v1/apps/{APP_A}/stream",
                headers={"Authorization": f"Bearer {key}"},
            )
    finally:
        app.state.http_client = None

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.content == b"".join(chunks)
    assert fake.stream_flags[-1] is True
    assert str(fake.requests[0].url) == (
        f"http://telemetry-edge.test/internal/v1/apps/{APP_A}/stream"
    )
    assert fake.requests[0].headers["X-Edge-Service-Token"]
