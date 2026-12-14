"""Testes do TtnAdapter (#376)."""

import json
import uuid

import httpx2
import pytest
from linx_shared.core.exceptions import ExternalServiceError
from linx_shared.models.network_connection import NetworkConnection
from linx_shared.schemas.device import DeviceCreate
from linx_shared.security.secrets import (
    encrypt_secret,
    load_secret_encryption_key,
)

from control_api.config import settings
from control_api.providers.base import ProviderValidationError
from control_api.providers.ttn_adapter import TtnAdapter

BASE_URL = "https://eu1.cloud.thethings.network"
API_KEY = "NNSXS.test-key"
APP_ID = "my-ttn-app"
DEV_EUI = "0102030405060708"
JOIN_EUI = "0011223344556677"
APP_KEY = "00112233445566778899aabbccddeeff"


def connection(config: dict) -> NetworkConnection:
    blob = encrypt_secret(
        json.dumps(config),
        load_secret_encryption_key(settings.linx_encryption_key),
    )
    return NetworkConnection(
        id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        app_id=uuid.uuid4(),
        name="TTN",
        provider_type="ttn",
        config_encrypted=blob.encode("utf-8"),
        ingest_token_hash=b"x" * 32,
        is_default=True,
        status="active",
    )


def _client(handler):
    return httpx2.Client(transport=httpx2.MockTransport(handler))


def test_validate_connection_uses_base_url_and_key():
    captured = {}

    def handler(request):
        captured["url"] = str(request.url)
        captured["auth"] = request.headers["authorization"]
        return httpx2.Response(200, json={})

    adapter = TtnAdapter(client=_client(handler))
    adapter.validate_connection(
        connection(
            {
                "base_url": BASE_URL,
                "api_key": API_KEY,
                "application_id": APP_ID,
            }
        )
    )

    assert captured["url"] == (f"{BASE_URL}/api/v3/applications/{APP_ID}")
    assert captured["auth"] == f"Bearer {API_KEY}"


def test_validate_connection_http_error_raises():
    adapter = TtnAdapter(
        client=_client(lambda request: httpx2.Response(401, json={}))
    )

    with pytest.raises(ProviderValidationError, match="status 401"):
        adapter.validate_connection(
            connection(
                {
                    "base_url": BASE_URL,
                    "api_key": API_KEY,
                    "application_id": APP_ID,
                }
            )
        )


def test_validate_connection_transport_error_raises():
    def handler(request):
        raise httpx2.ConnectError("offline")

    adapter = TtnAdapter(client=_client(handler))

    with pytest.raises(ProviderValidationError, match="request failed"):
        adapter.validate_connection(
            connection(
                {
                    "base_url": BASE_URL,
                    "api_key": API_KEY,
                    "application_id": APP_ID,
                }
            )
        )


def test_validate_connection_rejects_private_base_url():
    adapter = TtnAdapter(client=_client(lambda request: httpx2.Response(200)))

    with pytest.raises(ProviderValidationError, match="invalid base_url"):
        adapter.validate_connection(
            connection(
                {
                    "base_url": "http://169.254.169.254/latest/meta-data",
                    "api_key": API_KEY,
                    "application_id": APP_ID,
                }
            )
        )


def test_validate_connection_requires_config():
    adapter = TtnAdapter(client=_client(lambda request: httpx2.Response(200)))

    with pytest.raises(ProviderValidationError, match="requires"):
        adapter.validate_connection(connection({"base_url": BASE_URL}))


def _device() -> DeviceCreate:
    return DeviceCreate(
        dev_eui=DEV_EUI,
        app_id=uuid.uuid4(),
        join_eui=JOIN_EUI,
        app_key=APP_KEY,
        device_profile_id=uuid.uuid4(),
    )


def _ttn_connection() -> NetworkConnection:
    return connection(
        {
            "base_url": BASE_URL,
            "api_key": API_KEY,
            "application_id": APP_ID,
            "frequency_plan_id": "AU_915_928_FSB_2",
            "lorawan_version": "1.0.3",
            "lorawan_phy_version": "1.0.3-a",
        }
    )


def test_provision_creates_identity_join_network_application_in_order():
    calls: list[dict] = []

    def handler(request):
        calls.append(
            {
                "method": request.method,
                "url": str(request.url),
                "json": json.loads(request.content or b"{}"),
            }
        )
        return httpx2.Response(200, json={})

    adapter = TtnAdapter(client=_client(handler))
    adapter.provision_device(_device(), APP_KEY, _ttn_connection())

    assert [(call["method"], call["url"]) for call in calls] == [
        ("POST", f"{BASE_URL}/api/v3/applications/{APP_ID}/devices"),
        (
            "PUT",
            f"{BASE_URL}/api/v3/js/applications/{APP_ID}"
            f"/devices/{DEV_EUI}",
        ),
        (
            "PUT",
            f"{BASE_URL}/api/v3/ns/applications/{APP_ID}"
            f"/devices/{DEV_EUI}",
        ),
        (
            "PUT",
            f"{BASE_URL}/api/v3/as/applications/{APP_ID}"
            f"/devices/{DEV_EUI}",
        ),
    ]
    assert calls[0]["json"]["end_device"]["ids"]["device_id"] == DEV_EUI
    assert calls[1]["json"]["end_device"]["root_keys"]["app_key"]["key"] == (
        APP_KEY
    )
    assert calls[2]["json"]["end_device"]["frequency_plan_id"] == (
        "AU_915_928_FSB_2"
    )
    assert calls[2]["json"]["end_device"]["supports_join"] is True


def test_provision_rolls_back_on_network_failure():
    calls: list[tuple[str, str]] = []

    def handler(request):
        calls.append((request.method, str(request.url)))
        if "/ns/" in str(request.url):
            return httpx2.Response(500, json={})
        return httpx2.Response(200, json={})

    adapter = TtnAdapter(client=_client(handler))

    with pytest.raises(ExternalServiceError):
        adapter.provision_device(_device(), APP_KEY, _ttn_connection())

    deletes = [url for method, url in calls if method == "DELETE"]
    assert deletes == [
        f"{BASE_URL}/api/v3/as/applications/{APP_ID}/devices/{DEV_EUI}",
        f"{BASE_URL}/api/v3/ns/applications/{APP_ID}/devices/{DEV_EUI}",
        f"{BASE_URL}/api/v3/js/applications/{APP_ID}/devices/{DEV_EUI}",
        f"{BASE_URL}/api/v3/applications/{APP_ID}/devices/{DEV_EUI}",
    ]


def test_deprovision_deletes_as_ns_js_is_in_order():
    calls: list[tuple[str, str]] = []

    def handler(request):
        calls.append((request.method, str(request.url)))
        return httpx2.Response(204)

    adapter = TtnAdapter(client=_client(handler))
    adapter.deprovision_device(DEV_EUI, _ttn_connection())

    assert calls == [
        (
            "DELETE",
            f"{BASE_URL}/api/v3/as/applications/{APP_ID}"
            f"/devices/{DEV_EUI}",
        ),
        (
            "DELETE",
            f"{BASE_URL}/api/v3/ns/applications/{APP_ID}"
            f"/devices/{DEV_EUI}",
        ),
        (
            "DELETE",
            f"{BASE_URL}/api/v3/js/applications/{APP_ID}"
            f"/devices/{DEV_EUI}",
        ),
        (
            "DELETE",
            f"{BASE_URL}/api/v3/applications/{APP_ID}/devices/{DEV_EUI}",
        ),
    ]


def test_configure_ingest_puts_ttn_webhook(monkeypatch):
    captured: dict = {}

    def handler(request):
        captured["method"] = request.method
        captured["url"] = str(request.url)
        captured["json"] = json.loads(request.content or b"{}")
        return httpx2.Response(200, json={})

    monkeypatch.setattr(
        settings, "linx_public_base_url", "https://api.linx.test"
    )
    conn = _ttn_connection()
    adapter = TtnAdapter(client=_client(handler))

    adapter.configure_ingest(conn, "linx_ingest_secret")

    webhook_id = f"linx-{conn.id}"
    assert captured["method"] == "PUT"
    assert captured["url"] == (
        f"{BASE_URL}/api/v3/as/webhooks/{APP_ID}/{webhook_id}"
    )
    webhook = captured["json"]["webhook"]
    assert webhook["base_url"] == (
        "https://api.linx.test/api/v1/ingest/v1/ttn"
    )
    assert webhook["format"] == "json"
    assert webhook["headers"]["Authorization"] == ("Bearer linx_ingest_secret")
    assert webhook["uplink_message"]["path"] == f"/{conn.id}"
    assert webhook["join_accept"]["path"] == f"/{conn.id}"


def test_configure_ingest_requires_public_base_url(monkeypatch):
    monkeypatch.setattr(settings, "linx_public_base_url", "")
    adapter = TtnAdapter(client=_client(lambda request: httpx2.Response(200)))

    with pytest.raises(ProviderValidationError, match="LINX_PUBLIC_BASE_URL"):
        adapter.configure_ingest(_ttn_connection(), "linx_ingest_secret")


def test_deprovision_ingest_ignores_404():
    adapter = TtnAdapter(
        client=_client(lambda request: httpx2.Response(404, json={}))
    )

    adapter.deprovision_ingest(_ttn_connection())
