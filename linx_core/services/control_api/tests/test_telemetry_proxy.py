from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx2
import jwt
import pytest
from fastapi.testclient import TestClient
from linx_shared.auth import ACCESS_TOKEN_AUDIENCE, JWT_ISSUER
from linx_shared.models.application import Application
from linx_shared.models.device import Device
from linx_shared.models.tenant import Tenant

from control_api.main import app
from control_api.routes import devices as devices_module

DEV_EUI = "aabbccddeeff0011"
TELEMETRY_SERVICE_TOKEN = "test-telemetry-token-0123456789abcdef"
CONSUMER_URL = "http://telemetry_consumer:8000"

client = TestClient(app)


class FakeConsumerClient:
    """Substitui o httpx.Client da rota para não sair da rede de teste."""

    def __init__(self) -> None:
        self.error: Exception | None = None
        self.response = httpx2.Response(
            200, json={"items": [], "next_cursor": None}
        )
        self.requests: list[dict] = []

    def __enter__(self) -> "FakeConsumerClient":
        return self

    def __exit__(self, *exc_info: object) -> None:
        return None

    def get(self, url: str, params=None, headers=None) -> httpx2.Response:
        self.requests.append(
            {"url": url, "params": params, "headers": headers}
        )
        if self.error is not None:
            raise self.error
        return self.response


@pytest.fixture(autouse=True)
def consumer(monkeypatch) -> Generator[FakeConsumerClient, None, None]:
    fake = FakeConsumerClient()
    monkeypatch.setattr(devices_module, "_get_telemetry_client", lambda: fake)
    monkeypatch.setattr(
        devices_module.settings, "telemetry_consumer_url", CONSUMER_URL
    )
    monkeypatch.setattr(
        devices_module.settings,
        "telemetry_service_token",
        TELEMETRY_SERVICE_TOKEN,
    )
    yield fake


@pytest.fixture
def registered_device(db_session):
    """Tenant + aplicação + device persistidos na transação do teste."""
    tenant = Tenant(id=uuid4(), name="ACME")
    application = Application(id=uuid4(), tenant_id=tenant.id, name="Fábrica")
    device = Device(
        id=uuid4(),
        dev_eui=DEV_EUI,
        app_id=application.id,
        device_profile_id=uuid4(),
        join_eui="0011223344556677",
        app_key=bytes.fromhex("00112233445566778899aabbccddeeff"),
    )
    db_session.add(tenant)
    db_session.flush()
    db_session.add(application)
    db_session.flush()
    db_session.add(device)
    db_session.commit()
    return tenant, application, device


def _jwt_headers(
    jwt_private_key: str,
    tenant_id: str,
    *,
    permissions: list[str] | None = None,
) -> dict[str, str]:
    now = datetime.now(timezone.utc)
    claims = {
        "sub": str(uuid4()),
        "type": "access",
        "is_admin": False,
        "permissions": (
            [f"tenant:{tenant_id}:read"]
            if permissions is None
            else permissions
        ),
        "iss": JWT_ISSUER,
        "aud": ACCESS_TOKEN_AUDIENCE,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=5)).timestamp()),
    }
    token = jwt.encode(claims, jwt_private_key, algorithm="RS256")
    return {"Authorization": f"Bearer {token}"}


def test_telemetry_without_credentials_returns_401(registered_device):
    response = client.get("/api/v1/telemetry", params={"dev_eui": DEV_EUI})

    assert response.status_code == 401
    assert response.json() == {"detail": "Could not validate credentials"}


def test_telemetry_unknown_dev_eui_returns_404(
    registered_device, jwt_private_key
):
    tenant, _, _ = registered_device

    response = client.get(
        "/api/v1/telemetry",
        params={"dev_eui": "ffffffffffffffff"},
        headers=_jwt_headers(jwt_private_key, str(tenant.id)),
    )

    assert response.status_code == 404
    assert response.json() == {"detail": "Device not found!"}


def test_telemetry_from_other_tenant_returns_403(
    registered_device, jwt_private_key
):
    response = client.get(
        "/api/v1/telemetry",
        params={"dev_eui": DEV_EUI},
        headers=_jwt_headers(jwt_private_key, str(uuid4())),
    )

    assert response.status_code == 403
    assert response.json() == {"detail": "Tenant access denied"}


def test_telemetry_forwards_consumer_token_and_params(
    registered_device, jwt_private_key, consumer
):
    tenant, _, _ = registered_device
    payload = {
        "items": [
            {
                "time": "2026-12-13T17:00:00+00:00",
                "dev_eui": DEV_EUI,
                "payload": {"temperature": 21.5},
            }
        ],
        "next_cursor": "cursor-1",
    }
    consumer.response = httpx2.Response(200, json=payload)

    response = client.get(
        "/api/v1/telemetry",
        params={"dev_eui": DEV_EUI.upper(), "limit": 50, "before": "cur-0"},
        headers=_jwt_headers(jwt_private_key, str(tenant.id)),
    )

    assert response.status_code == 200
    assert response.json() == payload
    assert len(consumer.requests) == 1
    request = consumer.requests[0]
    assert request["url"] == f"{CONSUMER_URL}/telemetry"
    assert request["params"] == {
        "dev_eui": DEV_EUI,
        "limit": 50,
        "before": "cur-0",
    }
    assert request["headers"] == {"X-Service-Token": TELEMETRY_SERVICE_TOKEN}


def test_telemetry_collision_same_tenant_apps_returns_409(
    registered_device, jwt_private_key, db_session
):
    tenant, _, _ = registered_device
    other_app = Application(id=uuid4(), tenant_id=tenant.id, name="Outra app")
    db_session.add(other_app)
    db_session.flush()
    db_session.add(
        Device(
            id=uuid4(),
            dev_eui=DEV_EUI,
            app_id=other_app.id,
            device_profile_id=uuid4(),
            join_eui="0011223344556677",
            app_key=b"encrypted",
        )
    )
    db_session.commit()

    response = client.get(
        "/api/v1/telemetry",
        params={"dev_eui": DEV_EUI},
        headers=_jwt_headers(jwt_private_key, str(tenant.id)),
    )

    assert response.status_code == 409
    assert response.json() == {
        "detail": "Multiple devices found for this dev_eui!"
    }


def test_telemetry_collision_resolves_device_of_principal_tenant(
    registered_device, jwt_private_key, db_session, consumer
):
    tenant, _, _ = registered_device
    other_tenant = Tenant(id=uuid4(), name="Outro")
    other_app = Application(
        id=uuid4(), tenant_id=other_tenant.id, name="Outra"
    )
    db_session.add_all([other_tenant, other_app])
    db_session.flush()
    db_session.add(
        Device(
            id=uuid4(),
            dev_eui=DEV_EUI,
            app_id=other_app.id,
            device_profile_id=uuid4(),
            join_eui="0011223344556677",
            app_key=b"encrypted",
        )
    )
    db_session.commit()

    response = client.get(
        "/api/v1/telemetry",
        params={"dev_eui": DEV_EUI},
        headers=_jwt_headers(jwt_private_key, str(tenant.id)),
    )

    assert response.status_code == 200
    assert len(consumer.requests) == 1


def test_telemetry_without_consumer_config_returns_503(
    registered_device, jwt_private_key, monkeypatch
):
    tenant, _, _ = registered_device
    monkeypatch.setattr(devices_module.settings, "telemetry_service_token", "")

    response = client.get(
        "/api/v1/telemetry",
        params={"dev_eui": DEV_EUI},
        headers=_jwt_headers(jwt_private_key, str(tenant.id)),
    )

    assert response.status_code == 503
    assert response.json() == {"detail": "Telemetry backend not configured"}


def test_telemetry_consumer_network_error_returns_502(
    registered_device, jwt_private_key, consumer
):
    tenant, _, _ = registered_device
    consumer.error = httpx2.ConnectError("offline")

    response = client.get(
        "/api/v1/telemetry",
        params={"dev_eui": DEV_EUI},
        headers=_jwt_headers(jwt_private_key, str(tenant.id)),
    )

    assert response.status_code == 502
    assert response.json() == {"detail": "Telemetry backend unavailable"}


def test_telemetry_consumer_error_status_returns_502(
    registered_device, jwt_private_key, consumer
):
    tenant, _, _ = registered_device
    consumer.response = httpx2.Response(500, json={"detail": "boom"})

    response = client.get(
        "/api/v1/telemetry",
        params={"dev_eui": DEV_EUI},
        headers=_jwt_headers(jwt_private_key, str(tenant.id)),
    )

    assert response.status_code == 502
    assert response.json() == {"detail": "Telemetry backend error"}


def test_telemetry_consumer_422_is_mirrored(
    registered_device, jwt_private_key, consumer
):
    tenant, _, _ = registered_device
    consumer.response = httpx2.Response(422, json={"detail": "bad cursor"})

    response = client.get(
        "/api/v1/telemetry",
        params={"dev_eui": DEV_EUI, "before": "invalid"},
        headers=_jwt_headers(jwt_private_key, str(tenant.id)),
    )

    assert response.status_code == 422
    assert response.json() == {"detail": "Invalid telemetry cursor"}


def test_telemetry_consumer_non_json_body_returns_502(
    registered_device, jwt_private_key, consumer
):
    tenant, _, _ = registered_device
    consumer.response = httpx2.Response(200, text="not-json")

    response = client.get(
        "/api/v1/telemetry",
        params={"dev_eui": DEV_EUI},
        headers=_jwt_headers(jwt_private_key, str(tenant.id)),
    )

    assert response.status_code == 502
    assert response.json() == {"detail": "Telemetry backend invalid response"}


def test_telemetry_rejects_invalid_limit(registered_device, jwt_private_key):
    tenant, _, _ = registered_device

    response = client.get(
        "/api/v1/telemetry",
        params={"dev_eui": DEV_EUI, "limit": 0},
        headers=_jwt_headers(jwt_private_key, str(tenant.id)),
    )

    assert response.status_code == 422
