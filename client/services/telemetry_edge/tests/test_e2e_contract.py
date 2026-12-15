"""Testes de contrato ponta-a-ponta do endpoint externo do tenant.

Cobre o contrato de ``GET /api/v1/ext/v1/telemetry`` sobre a aplicação real
montada por ``create_app(with_lifespan=False)`` com um store em memória que
reproduz a semântica keyset de ``TelemetryStore.query``, além do contrato de
roteamento do nginx/compose para ``/ext/telemetry``.
"""

from __future__ import annotations

import hashlib
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from telemetry_edge.config import ConsumerSettings, settings
from telemetry_edge.credential_cache import CredentialCache
from telemetry_edge.main import create_app
from telemetry_edge.models import parse_timestamp
from telemetry_edge.store import _parse_cursor

REPO_ROOT = Path(__file__).resolve().parents[4]

APP_A = "app-a"
APP_B = "app-b"
ACTIVE_TOKEN = "linx_brd_active_token"
DISABLED_TOKEN = "linx_brd_disabled_token"


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _credential_payload(
    *,
    enabled: bool = True,
    token: str | None = ACTIVE_TOKEN,
) -> dict[str, Any]:
    return {
        "enabled": enabled,
        "token_hash": _hash(token) if token is not None else None,
        "token_prefix": "linx_brd" if token is not None else None,
    }


def _row(
    app_id: str,
    dev_eui: str,
    hour: int,
    *,
    event_type: str = "up",
    temperature: float = 21.5,
) -> dict[str, Any]:
    return {
        "time": datetime(2026, 12, 12, hour, 0, tzinfo=timezone.utc),
        "app_id": app_id,
        "dev_eui": dev_eui,
        "event_type": event_type,
        "payload": {"temperature": temperature},
        "rssi": -40,
        "snr": 8.5,
    }


class InMemoryTelemetryStore:
    """Store somente leitura com a mesma semântica keyset do store real."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = [dict(row) for row in rows]
        self.calls: list[dict[str, Any]] = []

    async def query(
        self,
        app_id: str,
        *,
        dev_eui: str | None = None,
        from_: str | None = None,
        to: str | None = None,
        limit: int = 100,
        before: str | None = None,
    ) -> list[dict[str, Any]]:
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
        if not app_id:
            raise ValueError("app_id é obrigatório")
        from_ts = parse_timestamp(from_) if from_ is not None else None
        to_ts = parse_timestamp(to) if to is not None else None
        cursor_time, cursor_dev, cursor_event = _parse_cursor(before)

        matched: list[dict[str, Any]] = []
        for row in self._rows:
            if row["app_id"] != app_id:
                continue
            if dev_eui is not None and row["dev_eui"] != dev_eui:
                continue
            row_time = parse_timestamp(row["time"])
            if from_ts is not None and row_time < from_ts:
                continue
            if to_ts is not None and row_time > to_ts:
                continue
            if cursor_time is not None:
                if row_time > cursor_time:
                    continue
                if row_time == cursor_time:
                    if cursor_dev is None or cursor_event is None:
                        continue
                    if (row["dev_eui"], row["event_type"]) <= (
                        cursor_dev,
                        cursor_event,
                    ):
                        continue
            matched.append(row)

        matched.sort(
            key=lambda row: (
                -parse_timestamp(row["time"]).timestamp(),
                row["dev_eui"],
                row["event_type"],
            )
        )
        return matched[:limit]


class FailingStore:
    def __init__(self, error: Exception) -> None:
        self._error = error
        self.calls: list[dict[str, Any]] = []

    async def query(self, app_id: str, **kwargs: Any) -> list[dict[str, Any]]:
        self.calls.append({"app_id": app_id, **kwargs})
        raise self._error


async def _make_app(
    app_id: str = APP_A,
    *,
    rows: list[dict[str, Any]] | None = None,
    payload: dict[str, Any] | None = None,
    with_cache: bool = True,
    store: Any = None,
):
    app_settings: ConsumerSettings = settings.model_copy(
        update={"app_id": app_id}
    )
    app = create_app(app_settings, with_lifespan=False)
    if store is None:
        store = InMemoryTelemetryStore(rows or [])
    app.state.store = store
    if with_cache:
        client = httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda request: httpx.Response(
                    200, json=payload or _credential_payload()
                )
            )
        )
        cache = CredentialCache(app_settings, client=client)
        await cache.refresh()
        await client.aclose()
        app.state.credential_cache = cache
    return app, store


def _bearer(token: str = ACTIVE_TOKEN) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _request(
    app,
    *,
    method: str = "GET",
    path: str = "/api/v1/ext/v1/telemetry",
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://test"
    ) as client:
        return await client.request(
            method,
            path,
            params=params or {},
            headers=headers,
        )


async def test_contract_shape_filter_pagination_and_app_isolation():
    rows = [
        _row(APP_A, "aabbcc", 12, event_type="up", temperature=12.0),
        _row(APP_A, "aabbcc", 12, event_type="status", temperature=12.5),
        _row(APP_A, "aabbcc", 11, temperature=11.0),
        _row(APP_A, "deadbeef", 9, temperature=9.0),
        _row(APP_B, "aabbcc", 13, temperature=13.0),
    ]
    app_a, store_a = await _make_app(APP_A, rows=rows)
    app_b, store_b = await _make_app(APP_B, rows=rows)

    all_a = await _request(app_a, headers=_bearer())
    assert all_a.status_code == 200
    body_a = all_a.json()
    assert set(body_a) == {"items", "next_cursor"}
    assert len(body_a["items"]) == 4
    assert {item["app_id"] for item in body_a["items"]} == {APP_A}
    assert ACTIVE_TOKEN not in all_a.text
    assert store_a.calls[-1]["app_id"] == APP_A
    assert store_a.calls[-1]["limit"] == 100

    filtered = await _request(
        app_a, params={"dev_eui": "aabbcc"}, headers=_bearer()
    )
    assert filtered.status_code == 200
    filtered_body = filtered.json()
    assert [item["dev_eui"] for item in filtered_body["items"]] == [
        "aabbcc",
        "aabbcc",
        "aabbcc",
    ]
    assert all(item["app_id"] == APP_A for item in filtered_body["items"])

    # Paginação keyset: mesmo timestamp desempata por (dev_eui, event_type)
    # e o cursor só avança; a última página vazia encerra com next_cursor
    # nulo.
    seen: list[tuple[str, str]] = []
    cursor: str | None = None
    for _ in range(6):
        params: dict[str, Any] = {"dev_eui": "aabbcc", "limit": 2}
        if cursor is not None:
            params["before"] = cursor
        response = await _request(app_a, params=params, headers=_bearer())
        assert response.status_code == 200
        body = response.json()
        assert set(body) == {"items", "next_cursor"}
        if not body["items"]:
            assert body["next_cursor"] is None
            break
        page_keys = [
            (item["timestamp"], item["event_type"]) for item in body["items"]
        ]
        assert all(value not in seen for value in page_keys)
        seen.extend(page_keys)
        cursor = body["next_cursor"]
        assert cursor
    else:  # pragma: no cover - salvaguarda contra loop infinito
        raise AssertionError("paginação não terminou")
    assert seen == [
        ("2026-12-12T12:00:00+00:00", "status"),
        ("2026-12-12T12:00:00+00:00", "up"),
        ("2026-12-12T11:00:00+00:00", "up"),
    ]

    ranged = await _request(
        app_a,
        params={
            "dev_eui": "aabbcc",
            "from": "2026-12-12T11:30:00Z",
            "to": "2026-12-12T12:30:00Z",
        },
        headers=_bearer(),
    )
    assert ranged.status_code == 200
    assert [item["event_type"] for item in ranged.json()["items"]] == [
        "status",
        "up",
    ]

    # Isolamento: o app do processo define o escopo; query string não troca
    # de tenant e outro processo só enxerga os próprios dados.
    spoofed = await _request(
        app_a,
        params={"app_id": APP_B},
        headers=_bearer(),
    )
    assert spoofed.status_code == 200
    assert all(item["app_id"] == APP_A for item in spoofed.json()["items"])
    assert store_a.calls[-1]["app_id"] == APP_A

    all_b = await _request(app_b, headers=_bearer())
    assert all_b.status_code == 200
    body_b = all_b.json()
    assert [item["app_id"] for item in body_b["items"]] == [APP_B]
    assert [item["timestamp"] for item in body_b["items"]] == [
        "2026-12-12T13:00:00+00:00"
    ]
    assert store_b.calls[-1]["app_id"] == APP_B

    unknown = await _request(
        app_a,
        params={"dev_eui": "missing"},
        headers=_bearer(),
    )
    assert unknown.status_code == 200
    assert unknown.json() == {"items": [], "next_cursor": None}


async def test_contract_error_statuses_and_secret_redaction(caplog):
    rows = [_row(APP_A, "aabbcc", 12)]
    app, store = await _make_app(APP_A, rows=rows)

    for headers in (
        None,
        {"Authorization": "Basic abc"},
        {"Authorization": "Bearer "},
        _bearer("linx_brd_wrong"),
    ):
        response = await _request(app, headers=headers)
        assert response.status_code == 401

    revoked_app, revoked_store = await _make_app(
        APP_A,
        rows=rows,
        payload=_credential_payload(token=None),
    )
    assert (await _request(revoked_app, headers=_bearer())).status_code == 401

    uncached_app, uncached_store = await _make_app(
        APP_A, rows=rows, with_cache=False
    )
    assert (await _request(uncached_app, headers=_bearer())).status_code == 401

    disabled_app, disabled_store = await _make_app(
        APP_A,
        rows=rows,
        payload=_credential_payload(enabled=False, token=DISABLED_TOKEN),
    )
    assert (
        await _request(disabled_app, headers=_bearer(DISABLED_TOKEN))
    ).status_code == 403

    invalid_queries = [
        {"before": "not-a-cursor"},
        {"before": "2026-12-12T12:00:00+00:00|aabbcc"},
        {"from": "not-a-date"},
        {"to": "not-a-date"},
        {"limit": 0},
        {"limit": 1001},
    ]
    for params in invalid_queries:
        response = await _request(app, params=params, headers=_bearer())
        assert response.status_code == 422, params

    assert store.calls == []
    assert revoked_store.calls == []
    assert uncached_store.calls == []
    assert disabled_store.calls == []

    missing_store_app, _ = await _make_app(APP_A, rows=rows, store=None)
    missing_store_app.state.store = None
    assert (
        await _request(missing_store_app, headers=_bearer())
    ).status_code == 503

    failing_store = FailingStore(ConnectionError("db down"))
    failing_app, _ = await _make_app(APP_A, store=failing_store)
    with caplog.at_level(logging.WARNING):
        failing = await _request(failing_app, headers=_bearer())
    assert failing.status_code == 503
    assert ACTIVE_TOKEN not in failing.text
    assert ACTIVE_TOKEN not in caplog.text
    assert "ConnectionError" in caplog.text

    for method in ("POST", "PUT", "PATCH", "DELETE"):
        response = await _request(app, method=method, headers=_bearer())
        assert response.status_code == 405, method


def test_nginx_and_compose_ext_proxy_contract():
    nginx_conf = (REPO_ROOT / "client" / "frontend" / "nginx.conf").read_text(
        encoding="utf-8"
    )
    ext_match = re.search(
        r"location \^~ /ext/ \{(?P<body>.*?)\n    \}",
        nginx_conf,
        re.DOTALL,
    )
    assert ext_match is not None, "location ^~ /ext/ ausente"
    ext_block = ext_match.group("body")
    assert "proxy_pass ${EXT_BACKEND_URL};" in ext_block
    assert "proxy_set_header Authorization $http_authorization;" in ext_block
    assert "X-Service-Token" not in ext_block
    assert "${BACKEND_URL}" not in ext_block
    assert "proxy_set_header Authorization" in ext_block
    assert nginx_conf.count("location ^~ /ext/") == 1

    api_match = re.search(
        r"location \^~ /api/ \{(?P<body>.*?)\n    \}",
        nginx_conf,
        re.DOTALL,
    )
    assert api_match is not None
    assert "/ext/" not in api_match.group("body")
    # O prefixo ^~ vence o fallback do SPA; a SPA continua no location /.
    assert "try_files $uri $uri/ /index.html;" in nginx_conf
    ext_index = nginx_conf.index("location ^~ /ext/")
    spa_index = nginx_conf.index("try_files $uri $uri/ /index.html;")
    assert ext_index < spa_index

    dockerfile = (REPO_ROOT / "client" / "frontend" / "Dockerfile").read_text(
        encoding="utf-8"
    )
    assert (
        "ENV EXT_BACKEND_URL=http://127.0.0.1:8000/api/v1/ext/v1/"
        in dockerfile
    )

    compose = (REPO_ROOT / "client" / "docker-compose.yml").read_text(
        encoding="utf-8"
    )
    assert (
        "EXT_BACKEND_URL=${EXT_BACKEND_URL:-"
        "http://telemetry_edge:8000/api/v1/ext/v1/}" in compose
    )
    assert "timescaledb-central" not in compose
    edge_match = re.search(
        r"\n  telemetry_edge:\n(?P<body>.*?)(?=\n  [a-zA-Z0-9_-]+:\n)",
        compose,
        re.DOTALL,
    )
    assert edge_match is not None, "serviço telemetry_edge ausente"
    edge_block = edge_match.group("body")
    assert "APP_ID=${APP_ID}" in edge_block
    assert "DB_HOST=timescaledb" in edge_block
    assert "client/services/telemetry_edge/Dockerfile" in edge_block

    tls_conf = (
        REPO_ROOT / "client" / "frontend" / "nginx-tls.conf"
    ).read_text(encoding="utf-8")
    assert "proxy_pass http://$frontend;" in tls_conf
