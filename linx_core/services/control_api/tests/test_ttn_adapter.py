"""Testes do TtnAdapter (#376)."""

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
from control_api.providers.ttn_adapter import TtnAdapter

BASE_URL = "https://eu1.cloud.thethings.network"
API_KEY = "NNSXS.test-key"
APP_ID = "my-ttn-app"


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


def test_send_downlink_4xx_raises_permanent_error():
    adapter = TtnAdapter(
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
    adapter = TtnAdapter(
        client=_client(lambda request: httpx2.Response(503, json={}))
    )

    with pytest.raises(ExternalServiceError, match="ttn.send_downlink"):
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
