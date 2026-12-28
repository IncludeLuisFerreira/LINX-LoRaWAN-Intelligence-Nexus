"""Contrato ponta-a-ponta do endpoint externo de leitura do tenant.

Exercita o caminho real ``telemetry_consumer -> TimescaleDB -> telemetry_edge``
com credencial sincronizada de um stub do ``control_api`` e valida o
roteamento configurado no nginx/compose para ``/ext/telemetry``.
"""

from __future__ import annotations

import re
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Callable

import httpx
import pytest
from conftest import (APP_ID, EXTERNAL_READ_TOKEN, ROOT, TELEMETRY_EDGE_HTTP,
                      compose, rabbit_queue_stats)

pytestmark = pytest.mark.integration

EDGE_PATH = "/api/v1/ext/v1/telemetry"
AUTH_HEADERS = {"Authorization": f"Bearer {EXTERNAL_READ_TOKEN}"}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def wait_until(predicate: Callable[[], bool], timeout: float = 20.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.5)
    return bool(predicate())


def edge_get(
    params: dict[str, Any] | None = None,
    *,
    headers: dict[str, str] | None = AUTH_HEADERS,
) -> httpx.Response:
    return httpx.get(
        f"{TELEMETRY_EDGE_HTTP}{EDGE_PATH}",
        params=params or {},
        headers=headers,
        timeout=10,
    )


def envelope(dev_eui: str, ts: str, temperature: float) -> dict[str, Any]:
    return {
        "app_id": APP_ID,
        "dev_eui": dev_eui,
        "event_type": "up",
        "payload": {"temperature": temperature},
        "timestamp": ts,
        "rssi": -70,
        "snr": 7.0,
    }


def wait_edge_authorized(params: dict[str, Any], timeout: float = 30.0):
    last: httpx.Response | None = None
    deadline = time.time() + timeout

    def _ready() -> bool:
        nonlocal last
        try:
            last = edge_get(params)
        except httpx.HTTPError:
            return False
        return last.status_code == 200

    if not wait_until(_ready, timeout=timeout):
        status = last.status_code if last is not None else "sem resposta"
        raise AssertionError(
            "telemetry_edge não respondeu 200 com credencial sincronizada "
            f"em {timeout}s (último status: {status})"
        )
    return last


def test_tenant_endpoint_contract_with_real_stack(
    publish_amqp: Any, db_count: Any, db_scalar: Any
) -> None:
    dev_a = "70b3d57ed0010aaa"
    dev_b = "70b3d57ed0010bbb"
    ts_a1 = "2026-12-12T10:00:00Z"
    ts_a2 = "2026-12-12T11:00:00Z"
    ts_b = "2026-12-12T12:00:00Z"

    assert publish_amqp(envelope(dev_a, ts_a1, 10.0))
    assert publish_amqp(envelope(dev_a, ts_a2, 11.0))
    assert publish_amqp(envelope(dev_b, ts_b, 12.0))
    assert wait_until(lambda: db_count(dev_a) == "2")
    assert wait_until(lambda: db_count(dev_b) == "1")

    filtered = wait_edge_authorized({"dev_eui": dev_a})
    assert filtered is not None
    body = filtered.json()
    assert set(body) == {"items", "next_cursor"}
    assert [item["dev_eui"] for item in body["items"]] == [dev_a, dev_a]
    assert [item["timestamp"] for item in body["items"]] == [
        "2026-12-12T11:00:00+00:00",
        "2026-12-12T10:00:00+00:00",
    ]
    assert all(item["app_id"] == APP_ID for item in body["items"])
    assert EXTERNAL_READ_TOKEN not in filtered.text

    by_dev_b = edge_get({"dev_eui": dev_b})
    assert by_dev_b.status_code == 200
    assert [item["dev_eui"] for item in by_dev_b.json()["items"]] == [dev_b]

    # Paginação por cursor até a página vazia final.
    seen: list[str] = []
    cursor: str | None = None
    for _ in range(5):
        params: dict[str, Any] = {"dev_eui": dev_a, "limit": 1}
        if cursor is not None:
            params["before"] = cursor
        response = edge_get(params)
        assert response.status_code == 200
        page = response.json()
        if not page["items"]:
            assert page["next_cursor"] is None
            break
        seen.extend(item["timestamp"] for item in page["items"])
        cursor = page["next_cursor"]
        assert cursor
    else:  # pragma: no cover - salvaguarda contra loop infinito
        raise AssertionError("paginação não terminou")
    assert seen == [
        "2026-12-12T11:00:00+00:00",
        "2026-12-12T10:00:00+00:00",
    ]

    # Linha de outro app no mesmo banco nunca aparece no endpoint do tenant.
    other_app = "other-integration-app"
    db_scalar(
        "INSERT INTO telemetry "
        "(time, dev_eui, payload, rssi, snr, app_id, event_type) VALUES "
        "('2026-12-12T13:00:00Z', '70b3d57ed0010aaa', "
        "'{\"temperature\": 99}'::jsonb, -1, 0, "
        f"'{other_app}', 'up') ON CONFLICT DO NOTHING;"
    )
    isolated = edge_get({"dev_eui": dev_a, "limit": 100})
    assert isolated.status_code == 200
    isolated_items = isolated.json()["items"]
    assert isolated_items
    assert all(item["app_id"] == APP_ID for item in isolated_items)
    assert all(item["payload"].get("temperature") != 99 for item in isolated_items)

    unknown = edge_get({"dev_eui": "does-not-exist"})
    assert unknown.status_code == 200
    assert unknown.json() == {"items": [], "next_cursor": None}

    assert edge_get(headers=None).status_code == 401
    assert edge_get(headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert edge_get({"limit": 0}).status_code == 422
    assert edge_get({"before": "not-a-cursor"}).status_code == 422
    assert edge_get({"from": "not-a-date"}).status_code == 422
    assert (
        httpx.post(
            f"{TELEMETRY_EDGE_HTTP}{EDGE_PATH}",
            headers=AUTH_HEADERS,
            timeout=10,
        ).status_code
        == 405
    )

    logs = compose("logs", "--no-color", "telemetry_edge").stdout
    assert EXTERNAL_READ_TOKEN not in logs


def test_canonical_ingest_persists_and_serves_from_tenant_edge(
    publish_canonical: Any, db_count: Any
) -> None:
    """Ingestão externa em linx.telemetry.<app_id>.events chega ao consumer."""
    dev = "70b3d57ed0010ccc"
    ts = "2026-12-12T14:00:00Z"
    event = {
        "event": "uplink",
        "event_id": str(uuid.uuid4()),
        "provider": "ttn",
        "app_id": APP_ID,
        "dev_eui": dev,
        "timestamp": ts,
        "payload_raw": "AQIDBA==",
        "decoded": {"temperature": 31.5},
        "radio": {"rssi": -88, "snr": 6.5, "gateway_id": "gw-01"},
        "network_connection_id": str(uuid.uuid4()),
    }

    edge_queue = f"linx.telemetry.{APP_ID}.edge"
    assert wait_until(
        lambda: rabbit_queue_stats(edge_queue).get("consumers", 0) >= 1,
        timeout=30.0,
    )
    before = rabbit_queue_stats(edge_queue).get("message_stats") or {}
    before_publish = int(before.get("publish", 0))
    before_ack = int(before.get("ack", 0))

    assert publish_canonical(event)
    assert wait_until(lambda: db_count(dev) == "1", timeout=30.0)
    assert wait_until(
        lambda: (
            int(
                (rabbit_queue_stats(edge_queue).get("message_stats") or {})
                .get("publish", 0)
            )
            > before_publish
            and int(
                (rabbit_queue_stats(edge_queue).get("message_stats") or {})
                .get("ack", 0)
            )
            > before_ack
        ),
        timeout=30.0,
    )

    response = wait_edge_authorized({"dev_eui": dev})
    body = response.json()
    assert len(body["items"]) == 1
    item = body["items"][0]
    assert item["app_id"] == APP_ID
    assert item["dev_eui"] == dev
    assert item["event_type"] == "up"
    assert item["rssi"] == -88
    assert item["snr"] == 6.5
    assert item["payload"]["temperature"] == 31.5
    assert item["payload"]["provider"] == "ttn"
    assert item["payload"]["payload_raw"] == "AQIDBA=="
    assert item["payload"]["network_connection_id"] == (event["network_connection_id"])
    assert item["timestamp"] == "2026-12-12T14:00:00+00:00"


def test_nginx_ext_proxy_and_compose_contract() -> None:
    nginx_conf = (ROOT / "client" / "frontend" / "nginx.conf").read_text(
        encoding="utf-8"
    )
    ext_match = re.search(
        r"location \^~ /ext/ \{(?P<body>.*?)\n    \}",
        nginx_conf,
        re.DOTALL,
    )
    assert ext_match is not None
    ext_block = ext_match.group("body")
    assert "proxy_pass ${EXT_BACKEND_URL};" in ext_block
    assert "proxy_set_header Authorization $http_authorization;" in ext_block
    assert "X-Service-Token" not in ext_block
    assert "${BACKEND_URL}" not in ext_block

    compose_text = (ROOT / "client" / "docker-compose.yml").read_text(encoding="utf-8")
    assert (
        "EXT_BACKEND_URL=${EXT_BACKEND_URL:-"
        "http://telemetry_edge:8000/api/v1/ext/v1/}" in compose_text
    )
    assert (ROOT / "client" / "frontend" / "Dockerfile").read_text(
        encoding="utf-8"
    ).find("ENV EXT_BACKEND_URL=http://127.0.0.1:8000/api/v1/ext/v1/") != -1
    stack = (
        ROOT / "tests" / "integration" / "telemetry" / "docker-compose.stack.yml"
    ).read_text(encoding="utf-8")
    assert "client/services/telemetry_edge/Dockerfile" in stack
    assert "CONTROL_API_URL=http://credential_stub:8080" in stack
    assert "RABBITMQ_TENANT_PASSWORD:?" in stack
