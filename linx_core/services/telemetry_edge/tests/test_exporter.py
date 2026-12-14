"""Testes do exporter HTTP de telemetria."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace

import httpx

from telemetry_edge.exporter import TelemetryExporter
from telemetry_edge.models import TelemetryItem

DEV_EUI = "0102030405060708"


def _settings(**overrides):
    values = {
        "telemetry_export_url": "https://board.test/ingest",
        "telemetry_export_format": "generic",
        "telemetry_export_headers": "{}",
        "telemetry_export_device_tokens": "{}",
        "telemetry_export_timeout_seconds": 2.0,
        "telemetry_export_retry_attempts": 1,
        "telemetry_export_retry_backoff_seconds": 0.0,
        "telemetry_export_queue_size": 10,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _item() -> TelemetryItem:
    return TelemetryItem(
        dev_eui=DEV_EUI,
        event_type="up",
        payload={
            "temperature": 23.5,
            "payload_raw": "AQID",
            "provider": "ttn",
            "network_connection_id": "conn-1",
        },
        timestamp=datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc),
        rssi=-87,
        snr=9.5,
    )


def test_generic_export_posts_linx_envelope():
    captured = {}

    async def handler(request):
        captured["url"] = str(request.url)
        captured["json"] = json.loads(request.content)
        captured["headers"] = dict(request.headers)
        return httpx.Response(200)

    async def run():
        exporter = TelemetryExporter(
            _settings(telemetry_export_headers='{"X-Key":"secret"}'),
            transport=httpx.MockTransport(handler),
        )
        try:
            assert await exporter.send_once("app-1", _item()) is True
        finally:
            await exporter.stop()

    asyncio.run(run())

    assert captured["url"] == "https://board.test/ingest"
    assert captured["headers"]["x-key"] == "secret"
    assert captured["json"]["app_id"] == "app-1"
    assert captured["json"]["dev_eui"] == DEV_EUI
    assert captured["json"]["payload"]["temperature"] == 23.5


def test_thingsboard_export_uses_device_token_and_values():
    captured = {}

    async def handler(request):
        captured["url"] = str(request.url)
        captured["json"] = json.loads(request.content)
        return httpx.Response(200)

    async def run():
        exporter = TelemetryExporter(
            _settings(
                telemetry_export_url="https://thingsboard.test",
                telemetry_export_format="thingsboard",
                telemetry_export_device_tokens=(
                    '{"0102030405060708":"device-token"}'
                ),
            ),
            transport=httpx.MockTransport(handler),
        )
        try:
            assert await exporter.send_once("app-1", _item()) is True
        finally:
            await exporter.stop()

    asyncio.run(run())

    assert captured["url"] == (
        "https://thingsboard.test/api/v1/device-token/telemetry"
    )
    assert captured["json"]["ts"] == 1797163200000
    values = captured["json"]["values"]
    assert values["temperature"] == 23.5
    assert values["rssi"] == -87
    assert values["snr"] == 9.5
    assert "payload_raw" not in values
    assert "provider" not in values
    assert "network_connection_id" not in values


def test_thingsboard_skips_unknown_device_token():
    calls = []

    async def handler(request):
        calls.append(request)
        return httpx.Response(200)

    async def run():
        exporter = TelemetryExporter(
            _settings(
                telemetry_export_url="https://thingsboard.test",
                telemetry_export_format="thingsboard",
            ),
            transport=httpx.MockTransport(handler),
        )
        try:
            assert await exporter.send_once("app-1", _item()) is False
        finally:
            await exporter.stop()

    asyncio.run(run())
    assert calls == []


def test_export_disabled_without_url():
    async def run():
        exporter = TelemetryExporter(_settings(telemetry_export_url=""))
        try:
            assert exporter.enabled is False
            assert await exporter.send_once("app-1", _item()) is False
        finally:
            await exporter.stop()

    asyncio.run(run())
