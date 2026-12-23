"""Testes do EverynetAdapter (#376)."""

import json
import uuid

import httpx2
import pytest
from linx_shared.core.exceptions import ExternalServiceError
from linx_shared.models.network_connection import NetworkConnection
from linx_shared.security.secrets import (
    encrypt_secret,
    load_secret_encryption_key,
)

from control_api.config import settings
from control_api.providers.base import (
    ProviderPermanentError,
    ProviderValidationError,
)
from control_api.providers.everynet_adapter import EverynetAdapter

BASE_URL = "https://api.everynet.com"
API_KEY = "everynet-test-key"
APP_ID = "my-everynet-app"


def connection(config: dict) -> NetworkConnection:
    blob = encrypt_secret(
        json.dumps(config),
        load_secret_encryption_key(settings.linx_encryption_key),
    )
    return NetworkConnection(
        id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        app_id=uuid.uuid4(),
        name="Everynet",
        provider_type="everynet",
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

    adapter = EverynetAdapter(client=_client(handler))
    adapter.validate_connection(
        connection(
            {
                "base_url": BASE_URL,
                "api_key": API_KEY,
                "application_id": APP_ID,
            }
        )
    )

    assert captured["url"] == (f"{BASE_URL}/1.0/applications/{APP_ID}")
    assert captured["auth"] == f"Bearer {API_KEY}"


def test_validate_connection_http_error_raises():
    adapter = EverynetAdapter(
        client=_client(lambda request: httpx2.Response(403, json={}))
    )

    with pytest.raises(ProviderValidationError, match="status 403"):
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

    adapter = EverynetAdapter(client=_client(handler))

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
    adapter = EverynetAdapter(
        client=_client(lambda request: httpx2.Response(200))
    )

    with pytest.raises(ProviderValidationError, match="invalid base_url"):
        adapter.validate_connection(
            connection(
                {
                    "base_url": "https://192.168.0.10",
                    "api_key": API_KEY,
                    "application_id": APP_ID,
                }
            )
        )


def test_validate_connection_requires_config():
    adapter = EverynetAdapter(
        client=_client(lambda request: httpx2.Response(200))
    )

    with pytest.raises(ProviderValidationError, match="requires"):
        adapter.validate_connection(connection({"base_url": BASE_URL}))


def test_send_downlink_4xx_raises_permanent_error():
    adapter = EverynetAdapter(
        client=_client(lambda request: httpx2.Response(404, json={}))
    )

    with pytest.raises(ProviderPermanentError, match="status 404"):
        adapter.send_downlink(
            "1122334455667788",
            b"\x01",
            10,
            False,
            connection(
                {
                    "base_url": BASE_URL,
                    "api_key": API_KEY,
                    "application_id": APP_ID,
                }
            ),
        )


def test_send_downlink_5xx_raises_transient_error():
    adapter = EverynetAdapter(
        client=_client(lambda request: httpx2.Response(503, json={}))
    )

    with pytest.raises(ExternalServiceError, match="everynet.send_downlink"):
        adapter.send_downlink(
            "1122334455667788",
            b"\x01",
            10,
            False,
            connection(
                {
                    "base_url": BASE_URL,
                    "api_key": API_KEY,
                    "application_id": APP_ID,
                }
            ),
        )
