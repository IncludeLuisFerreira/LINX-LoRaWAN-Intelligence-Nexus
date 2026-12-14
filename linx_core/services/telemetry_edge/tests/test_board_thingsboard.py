"""Adaptador ThingsBoard via Device HTTP API (#TBD)."""

import json
from uuid import uuid4

import httpx
import pytest

from telemetry_edge.boards.base import (
    BoardIntegrationRuntime,
    BoardSendResult,
)
from telemetry_edge.boards.contract import OutboundTelemetry
from telemetry_edge.boards.registry import adapter_for, all_adapters
from telemetry_edge.boards.thingsboard import ThingsBoardAdapter


def _runtime(device="aabbcc", token="tok"):
    return BoardIntegrationRuntime(
        id=uuid4(),
        application_id=uuid4(),
        kind="thingsboard",
        config={"base_url": "https://tb.test", "mode": "device_token"},
        credentials={"device_tokens": {device: token}},
        enabled=True,
    )


def _out(device="aabbcc"):
    return OutboundTelemetry(
        app_id="app",
        device_name=device,
        event_type="up",
        timestamp_ms=1797163200000,
        values={"temperature": 21.5},
    )


async def test_posts_device_http_payload():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(200)

    adapter = ThingsBoardAdapter(transport=httpx.MockTransport(handler))
    result = await adapter.send(_runtime(), [_out()])

    assert result == BoardSendResult(outcome="success", status_code=200)
    assert seen["url"] == "https://tb.test/api/v1/tok/telemetry"
    assert seen["body"] == [
        {"ts": 1797163200000, "values": {"temperature": 21.5}}
    ]


@pytest.mark.parametrize(
    "status,outcome",
    [
        (401, "dead"),
        (403, "dead"),
        (404, "dead"),
        (429, "retry"),
        (500, "retry"),
    ],
)
async def test_maps_status_to_outcome(status, outcome):
    adapter = ThingsBoardAdapter(
        transport=httpx.MockTransport(lambda r: httpx.Response(status))
    )
    assert (await adapter.send(_runtime(), [_out()])).outcome == outcome


async def test_network_error_is_retry():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom", request=request)

    adapter = ThingsBoardAdapter(transport=httpx.MockTransport(handler))
    result = await adapter.send(_runtime(), [_out()])
    assert result.outcome == "retry"
    assert "boom" in (result.error or "")


async def test_unmapped_device_is_dead_without_request():
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("não deveria haver request")

    adapter = ThingsBoardAdapter(transport=httpx.MockTransport(handler))
    result = await adapter.send(_runtime(device="other"), [_out()])
    assert result.outcome == "dead"
    assert result.error == "device_unmapped"


def test_registry_resolves_thingsboard_and_rejects_unknown():
    assert isinstance(adapter_for("thingsboard"), ThingsBoardAdapter)
    with pytest.raises(ValueError):
        adapter_for("other")


def test_all_adapters_uses_configured_timeout():
    adapters = all_adapters(timeout=3.5)
    assert adapters["thingsboard"].timeout == 3.5
