import base64
from collections.abc import Generator
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import jwt
import pytest
from fastapi.testclient import TestClient
from linx_shared.auth import ACCESS_TOKEN_AUDIENCE, JWT_ISSUER
from linx_shared.core.exceptions import ExternalServiceError
from linx_shared.db.base import engine, get_db
from linx_shared.models.application import Application
from linx_shared.models.device import Device
from linx_shared.models.tenant import Tenant
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

from control_api.dependencies import get_chirpstack_client
from control_api.main import app
from tests.fakes import FakeChirpStackClient

SERVICE_TOKEN = "test-service-token-0123456789abcdef"
DEV_EUI = "1122334455667788"
PROFILE_ID = uuid4()

client = TestClient(app, headers={"X-Service-Token": SERVICE_TOKEN})


@dataclass
class DownlinkContext:
    chirpstack: FakeChirpStackClient
    connection: Connection

    @property
    def enqueued(self) -> list[tuple[str, bytes, int, bool]]:
        return self.chirpstack.enqueued

    def create_tenant(self, name: str = "Tenant Downlink") -> str:
        session = Session(
            bind=self.connection,
            join_transaction_mode="create_savepoint",
        )
        try:
            tenant = Tenant(name=name, description="")
            session.add(tenant)
            session.commit()
            session.refresh(tenant)
            return str(tenant.id)
        finally:
            session.close()

    def create_application(self, tenant_id: str, name: str = "Fazenda") -> str:
        session = Session(
            bind=self.connection,
            join_transaction_mode="create_savepoint",
        )
        try:
            application = Application(tenant_id=tenant_id, name=name)
            session.add(application)
            session.commit()
            session.refresh(application)
            return str(application.id)
        finally:
            session.close()

    def create_device(
        self,
        app_id: str,
        dev_eui: str = DEV_EUI,
    ) -> None:
        session = Session(
            bind=self.connection,
            join_transaction_mode="create_savepoint",
        )
        try:
            session.add(
                Device(
                    dev_eui=dev_eui,
                    app_id=app_id,
                    device_profile_id=PROFILE_ID,
                    join_eui="0011223344556677",
                    app_key=b"encrypted-app-key",
                )
            )
            session.commit()
        finally:
            session.close()


@pytest.fixture(autouse=True)
def downlink_context(monkeypatch) -> Generator[DownlinkContext, None, None]:
    connection = engine.connect()
    transaction = connection.begin()

    def override_get_db() -> Generator[Session, None, None]:
        session = Session(
            bind=connection,
            join_transaction_mode="create_savepoint",
        )
        try:
            yield session
        finally:
            session.close()

    fake = FakeChirpStackClient()

    def override_chirpstack() -> FakeChirpStackClient:
        return fake

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_chirpstack_client] = override_chirpstack
    yield DownlinkContext(chirpstack=fake, connection=connection)
    app.dependency_overrides.pop(get_db, None)
    app.dependency_overrides.pop(get_chirpstack_client, None)
    transaction.rollback()
    connection.close()


def _jwt_headers(
    jwt_private_key: str,
    *,
    permissions: list[str] | None = None,
) -> dict[str, str]:
    now = datetime.now(timezone.utc)
    claims = {
        "sub": str(uuid4()),
        "type": "access",
        "is_admin": False,
        "permissions": permissions or [],
        "iss": JWT_ISSUER,
        "aud": ACCESS_TOKEN_AUDIENCE,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=5)).timestamp()),
    }
    token = jwt.encode(claims, jwt_private_key, algorithm="RS256")
    return {"Authorization": f"Bearer {token}"}


def _payload(**extra) -> dict:
    return {
        "dev_eui": DEV_EUI,
        "payload": "AQID",
        "f_port": 10,
        "confirmed": True,
        **extra,
    }


def _device(downlink_context: DownlinkContext) -> tuple[str, str]:
    tenant_id = downlink_context.create_tenant()
    app_id = downlink_context.create_application(tenant_id)
    downlink_context.create_device(app_id)
    return tenant_id, app_id


def test_enqueue_downlink_with_service_token_returns_202(downlink_context):
    _device(downlink_context)

    response = client.post("/api/v1/downlinks", json=_payload())

    assert response.status_code == 202
    assert response.json() == {"status": "queued"}
    assert downlink_context.enqueued == [(DEV_EUI, b"\x01\x02\x03", 10, True)]


def test_enqueue_downlink_with_jwt_permission_returns_202(
    downlink_context, jwt_private_key
):
    tenant_id, _ = _device(downlink_context)

    response = client.post(
        "/api/v1/downlinks",
        headers=_jwt_headers(
            jwt_private_key,
            permissions=["downlink:create", f"tenant:{tenant_id}:read"],
        ),
        json=_payload(),
    )

    assert response.status_code == 202
    assert downlink_context.enqueued == [(DEV_EUI, b"\x01\x02\x03", 10, True)]


def test_enqueue_downlink_collision_same_tenant_apps_returns_409(
    downlink_context, jwt_private_key
):
    tenant_id = downlink_context.create_tenant()
    app_one = downlink_context.create_application(tenant_id)
    app_two = downlink_context.create_application(tenant_id, "App 2")
    downlink_context.create_device(app_one)
    downlink_context.create_device(app_two)

    response = client.post(
        "/api/v1/downlinks",
        headers=_jwt_headers(
            jwt_private_key,
            permissions=["downlink:create", f"tenant:{tenant_id}:read"],
        ),
        json=_payload(),
    )

    assert response.status_code == 409
    assert response.json() == {
        "detail": "Multiple devices found for this dev_eui!"
    }
    assert downlink_context.enqueued == []


def test_enqueue_downlink_cross_tenant_collision_scoped_by_principal(
    downlink_context, jwt_private_key
):
    tenant_a = downlink_context.create_tenant("Tenant A")
    app_a = downlink_context.create_application(tenant_a)
    downlink_context.create_device(app_a)
    tenant_b = downlink_context.create_tenant("Tenant B")
    app_b = downlink_context.create_application(tenant_b)
    downlink_context.create_device(app_b)

    response = client.post(
        "/api/v1/downlinks",
        headers=_jwt_headers(
            jwt_private_key,
            permissions=[
                "downlink:create",
                f"tenant:{tenant_a}:read",
            ],
        ),
        json=_payload(),
    )

    assert response.status_code == 202
    assert downlink_context.enqueued == [(DEV_EUI, b"\x01\x02\x03", 10, True)]


def test_enqueue_downlink_service_token_collision_returns_409(
    downlink_context,
):
    tenant_a = downlink_context.create_tenant("Tenant A")
    downlink_context.create_device(
        downlink_context.create_application(tenant_a)
    )
    tenant_b = downlink_context.create_tenant("Tenant B")
    downlink_context.create_device(
        downlink_context.create_application(tenant_b)
    )

    response = client.post("/api/v1/downlinks", json=_payload())

    assert response.status_code == 409
    assert downlink_context.enqueued == []


def test_enqueue_downlink_without_permission_is_forbidden(
    downlink_context, jwt_private_key
):
    tenant_id, _ = _device(downlink_context)

    response = client.post(
        "/api/v1/downlinks",
        headers=_jwt_headers(
            jwt_private_key,
            permissions=[
                f"tenant:{tenant_id}:read",
                f"device:{tenant_id}:create",
            ],
        ),
        json=_payload(),
    )

    assert response.status_code == 403
    assert response.json() == {"detail": "Missing permission: downlink:create"}
    assert downlink_context.enqueued == []


def test_enqueue_downlink_of_other_tenant_is_forbidden(
    downlink_context, jwt_private_key
):
    _device(downlink_context)
    other_tenant = downlink_context.create_tenant("Tenant B")

    response = client.post(
        "/api/v1/downlinks",
        headers=_jwt_headers(
            jwt_private_key,
            permissions=[
                "downlink:create",
                f"tenant:{other_tenant}:read",
            ],
        ),
        json=_payload(),
    )

    assert response.status_code == 403
    assert response.json() == {"detail": "Tenant access denied"}
    assert downlink_context.enqueued == []


def test_enqueue_downlink_unknown_device_returns_404(downlink_context):
    tenant_id = downlink_context.create_tenant()
    downlink_context.create_application(tenant_id)

    response = client.post("/api/v1/downlinks", json=_payload())

    assert response.status_code == 404
    assert response.json() == {"detail": "Device not found!"}
    assert downlink_context.enqueued == []


def test_enqueue_downlink_invalid_base64_returns_422(downlink_context):
    _device(downlink_context)

    response = client.post(
        "/api/v1/downlinks", json=_payload(payload="not base64!")
    )

    assert response.status_code == 422
    assert downlink_context.enqueued == []


@pytest.mark.parametrize("f_port", [0, 224])
def test_enqueue_downlink_f_port_out_of_range_returns_422(
    downlink_context, f_port
):
    _device(downlink_context)

    response = client.post("/api/v1/downlinks", json=_payload(f_port=f_port))

    assert response.status_code == 422
    assert downlink_context.enqueued == []


def test_enqueue_downlink_chirpstack_failure_returns_202_and_queues(
    downlink_context,
):
    _device(downlink_context)
    downlink_context.chirpstack.enqueue_error = ExternalServiceError(
        service="chirpstack",
        operation="enqueue",
        message="boom",
    )

    response = client.post("/api/v1/downlinks", json=_payload())

    assert response.status_code == 202
    assert response.json() == {"status": "queued"}


def test_enqueue_downlink_without_credentials_returns_401(downlink_context):
    _device(downlink_context)

    response = client.post(
        "/api/v1/downlinks",
        headers={"X-Service-Token": ""},
        json=_payload(),
    )

    assert response.status_code == 401
    assert downlink_context.enqueued == []


def test_enqueue_downlink_payload_over_limit_returns_422(downlink_context):
    _device(downlink_context)
    oversized = base64.b64encode(b"a" * 243).decode()

    response = client.post(
        "/api/v1/downlinks", json=_payload(payload=oversized)
    )

    assert response.status_code == 422
    assert downlink_context.enqueued == []


def test_enqueue_downlink_base64_with_whitespace_returns_422(
    downlink_context,
):
    _device(downlink_context)

    response = client.post("/api/v1/downlinks", json=_payload(payload="AQ ID"))

    assert response.status_code == 422
    assert downlink_context.enqueued == []


def test_enqueue_downlink_normalizes_uppercase_dev_eui(downlink_context):
    tenant_id = downlink_context.create_tenant()
    app_id = downlink_context.create_application(tenant_id)
    downlink_context.create_device(app_id, dev_eui="aabbccddeeff0011")

    response = client.post(
        "/api/v1/downlinks",
        json=_payload(dev_eui="AABBCCDDEEFF0011"),
    )

    assert response.status_code == 202
    assert downlink_context.enqueued == [
        ("aabbccddeeff0011", b"\x01\x02\x03", 10, True)
    ]
