from collections.abc import Generator
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import UUID, uuid4

import jwt
import pytest
from chirpstack_api import api
from fastapi import HTTPException
from fastapi.testclient import TestClient
from linx_shared.auth import ACCESS_TOKEN_AUDIENCE, JWT_ISSUER
from linx_shared.core.exceptions import ExternalServiceError
from linx_shared.crypto import decrypt_app_key
from linx_shared.db.base import engine, get_db
from linx_shared.models.application import Application
from linx_shared.models.device import Device
from linx_shared.models.tenant import Tenant
from linx_shared.schemas.device import DeviceCreate
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from control_api import dependencies as deps_module
from control_api.config import settings
from control_api.dependencies import get_chirpstack_client
from control_api.main import app
from control_api.routes.devices import create_device
from tests.fakes import FakeChirpStackClient

SERVICE_TOKEN = "test-service-token-0123456789abcdef"
client = TestClient(app, headers={"X-Service-Token": SERVICE_TOKEN})

PROFILE_ID = "11111111-1111-4111-8111-111111111111"


@dataclass
class DeviceContext:
    chirpstack: FakeChirpStackClient
    connection: Connection

    @property
    def created(self) -> list[api.Device]:
        return self.chirpstack.created

    @property
    def deleted(self) -> list[str]:
        return self.chirpstack.deleted

    @property
    def created_keys(self) -> list[tuple[str, str]]:
        return self.chirpstack.created_keys

    @property
    def error(self) -> ExternalServiceError | None:
        return self.chirpstack.error

    @error.setter
    def error(self, value: ExternalServiceError | None) -> None:
        self.chirpstack.error = value

    @property
    def create_error(self) -> ExternalServiceError | None:
        return self.chirpstack.create_error

    @create_error.setter
    def create_error(self, value: ExternalServiceError | None) -> None:
        self.chirpstack.create_error = value

    @property
    def keys_error(self) -> ExternalServiceError | None:
        return self.chirpstack.keys_error

    @keys_error.setter
    def keys_error(self, value: ExternalServiceError | None) -> None:
        self.chirpstack.keys_error = value

    @property
    def profile_calls(self) -> list[str]:
        return self.chirpstack.profile_calls

    @property
    def profiles(self) -> list[api.DeviceProfileListItem]:
        return self.chirpstack.profiles

    @profiles.setter
    def profiles(self, value: list[api.DeviceProfileListItem]) -> None:
        self.chirpstack.profiles = value

    @property
    def profile_error(self) -> ExternalServiceError | None:
        return self.chirpstack.profile_error

    @profile_error.setter
    def profile_error(self, value: ExternalServiceError | None) -> None:
        self.chirpstack.profile_error = value

    def create_tenant(self, name: str = "Tenant Teste") -> str:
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
            application = Application(tenant_id=UUID(tenant_id), name=name)
            session.add(application)
            session.commit()
            session.refresh(application)
            return str(application.id)
        finally:
            session.close()

    def count_devices(self, app_id: UUID | None = None) -> int:
        session = Session(
            bind=self.connection,
            join_transaction_mode="create_savepoint",
        )
        try:
            query = session.query(Device)
            if app_id is not None:
                query = query.filter(Device.app_id == app_id)
            return query.count()
        finally:
            session.close()


@pytest.fixture(autouse=True)
def chirpstack(monkeypatch) -> Generator[DeviceContext, None, None]:
    """Isola o banco em uma transação revertida e mocka o ChirpStack."""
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
    fake.profiles = [api.DeviceProfileListItem(id=PROFILE_ID, name="perfil")]

    def override_chirpstack() -> FakeChirpStackClient:
        return fake

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_chirpstack_client] = override_chirpstack
    yield DeviceContext(chirpstack=fake, connection=connection)
    app.dependency_overrides.pop(get_db, None)
    app.dependency_overrides.pop(get_chirpstack_client, None)
    transaction.rollback()
    connection.close()


def _payload(app_id: str, dev_eui: str = "1122334455667788", **extra) -> dict:
    return {
        "dev_eui": dev_eui,
        "app_id": app_id,
        "join_eui": "0011223344556677",
        "app_key": "00112233445566778899aabbccddeeff",
        "device_profile_id": PROFILE_ID,
        **extra,
    }


def _jwt_headers(
    jwt_private_key: str,
    tenant_id: str,
    *,
    is_admin: bool = False,
    permissions: list[str] | None = None,
) -> dict[str, str]:
    now = datetime.now(timezone.utc)
    claims = {
        "sub": str(uuid4()),
        "type": "access",
        "is_admin": is_admin,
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


def test_create_device_with_nickname(chirpstack):
    tenant_id = chirpstack.create_tenant()
    app_id = chirpstack.create_application(tenant_id)

    response = client.post(
        "/api/v1/devices", json=_payload(app_id, nickname="Sensor Galpão")
    )

    assert response.status_code == 201
    assert response.json()["nickname"] == "Sensor Galpão"


def test_create_device_without_nickname_is_null(chirpstack):
    tenant_id = chirpstack.create_tenant()
    app_id = chirpstack.create_application(tenant_id)

    response = client.post("/api/v1/devices", json=_payload(app_id))

    assert response.status_code == 201
    assert response.json()["nickname"] is None


def test_create_device_blank_nickname_becomes_null(chirpstack):
    tenant_id = chirpstack.create_tenant()
    app_id = chirpstack.create_application(tenant_id)

    response = client.post(
        "/api/v1/devices", json=_payload(app_id, nickname="   ")
    )

    assert response.status_code == 201
    assert response.json()["nickname"] is None


def test_create_device_returns_201_with_full_body(chirpstack):
    tenant_id = chirpstack.create_tenant()
    app_id = chirpstack.create_application(tenant_id)

    response = client.post("/api/v1/devices", json=_payload(app_id))

    assert response.status_code == 201
    data = response.json()
    assert data["dev_eui"] == "1122334455667788"
    assert data["app_id"] == app_id
    assert data["join_eui"] == "0011223344556677"
    assert data["device_profile_id"] == PROFILE_ID
    assert data["id"] is not None
    assert data["created_at"] is not None
    assert data["updated_at"] is not None
    assert "app_key" not in data


def test_create_device_stores_encrypted_app_key(chirpstack):
    tenant_id = chirpstack.create_tenant()
    app_id = chirpstack.create_application(tenant_id)

    response = client.post("/api/v1/devices", json=_payload(app_id))

    assert response.status_code == 201
    session = Session(
        bind=chirpstack.connection,
        join_transaction_mode="create_savepoint",
    )
    try:
        stored = (
            session.query(Device)
            .filter(Device.dev_eui == "1122334455667788")
            .one()
        )
        assert isinstance(stored.app_key, bytes)
        assert stored.app_key != bytes.fromhex(
            "00112233445566778899aabbccddeeff"
        )
        assert (
            decrypt_app_key(
                stored.app_key,
                settings.app_key_encryption_key_bytes,
            )
            == "00112233445566778899aabbccddeeff"
        )
    finally:
        session.close()


def test_create_device_provisions_in_chirpstack(chirpstack):
    tenant_id = chirpstack.create_tenant()
    app_id = chirpstack.create_application(tenant_id)

    client.post("/api/v1/devices", json=_payload(app_id))

    assert len(chirpstack.created) == 1
    device = chirpstack.created[0]
    assert device.dev_eui == "1122334455667788"
    assert device.application_id == app_id
    assert device.join_eui == "0011223344556677"
    assert device.device_profile_id == PROFILE_ID
    assert device.name == "device-1122334455667788"
    assert chirpstack.profile_calls == [tenant_id]


def test_create_device_normalizes_hex_to_lowercase(chirpstack):
    tenant_id = chirpstack.create_tenant()
    app_id = chirpstack.create_application(tenant_id)

    response = client.post(
        "/api/v1/devices",
        json=_payload(app_id, dev_eui="AABBCCDDEEFF0011"),
    )

    assert response.status_code == 201
    assert response.json()["dev_eui"] == "aabbccddeeff0011"
    assert chirpstack.created[0].dev_eui == "aabbccddeeff0011"


def test_create_device_in_non_existent_app_returns_404(chirpstack):
    fake_id = uuid4()

    response = client.post("/api/v1/devices", json=_payload(str(fake_id)))

    assert response.status_code == 404
    assert response.json() == {"detail": "Application not found!"}
    assert chirpstack.created == []


def test_create_device_duplicate_dev_eui_returns_409(chirpstack):
    tenant_id = chirpstack.create_tenant()
    app_id = chirpstack.create_application(tenant_id)

    first = client.post("/api/v1/devices", json=_payload(app_id))
    assert first.status_code == 201

    second = client.post("/api/v1/devices", json=_payload(app_id))

    assert second.status_code == 409
    assert second.json() == {"detail": "Device already exists!"}
    assert len(chirpstack.created) == 1


def test_create_device_same_dev_eui_in_other_app_and_tenant_allowed(
    chirpstack,
):
    tenant_id = chirpstack.create_tenant()
    app_same_tenant = chirpstack.create_application(tenant_id)
    app_other_tenant = chirpstack.create_application(
        chirpstack.create_tenant("Outro tenant")
    )

    first = client.post("/api/v1/devices", json=_payload(app_same_tenant))
    same_tenant = client.post(
        "/api/v1/devices", json=_payload(app_same_tenant)
    )
    other_tenant = client.post(
        "/api/v1/devices", json=_payload(app_other_tenant)
    )

    assert first.status_code == 201
    assert same_tenant.status_code == 409
    assert same_tenant.json() == {"detail": "Device already exists!"}
    assert other_tenant.status_code == 201
    assert other_tenant.json()["dev_eui"] == first.json()["dev_eui"]
    app_other = chirpstack.create_application(tenant_id, "Outra app")
    other_app = client.post("/api/v1/devices", json=_payload(app_other))
    assert other_app.status_code == 201
    assert len(chirpstack.created) == 3


def test_create_device_invalid_dev_eui_returns_422(chirpstack):
    tenant_id = chirpstack.create_tenant()
    app_id = chirpstack.create_application(tenant_id)

    response = client.post(
        "/api/v1/devices",
        json=_payload(app_id, dev_eui="zzzzzzzzzzzzzzzz"),
    )

    assert response.status_code == 422


def test_create_device_chirpstack_failure_returns_502_and_does_not_save(
    chirpstack,
):
    tenant_id = chirpstack.create_tenant()
    app_id = chirpstack.create_application(tenant_id)
    chirpstack.error = ExternalServiceError(
        "chirpstack", "create_device", "boom"
    )

    response = client.post("/api/v1/devices", json=_payload(app_id))

    assert response.status_code == 502
    assert response.json() == {
        "detail": "Failed to provision device in ChirpStack: boom"
    }
    assert chirpstack.count_devices(UUID(app_id)) == 0


def test_create_device_create_failure_does_not_delete(chirpstack):
    tenant_id = chirpstack.create_tenant()
    app_id = chirpstack.create_application(tenant_id)
    chirpstack.create_error = ExternalServiceError(
        "chirpstack", "create_device", "boom"
    )

    response = client.post("/api/v1/devices", json=_payload(app_id))

    assert response.status_code == 502
    assert response.json() == {
        "detail": "Failed to provision device in ChirpStack: boom"
    }
    assert chirpstack.deleted == []
    assert chirpstack.count_devices(UUID(app_id)) == 0


def test_create_device_commit_other_unique_error_returns_409_no_delete():
    fake = FakeChirpStackClient()
    fake.profiles = [api.DeviceProfileListItem(id=PROFILE_ID, name="perfil")]
    app_id = uuid4()
    application = SimpleNamespace(id=app_id, tenant_id=uuid4())

    class _StubQuery:
        def filter(self, *args, **kwargs):
            return self

        def first(self):
            return None

    class _StubDb:
        def __init__(self) -> None:
            self.rolled_back = False

        def get(self, model, pk):
            if model is Application:
                return application
            return None

        def scalar(self, *args, **kwargs):
            return None

        def scalars(self, statement):
            if "tenant_quota" in str(statement):
                return SimpleNamespace(
                    one_or_none=lambda: None,
                    first=lambda: None,
                )
            return SimpleNamespace(
                one_or_none=lambda: SimpleNamespace(
                    id=application.tenant_id,
                    max_device_count=0,
                    max_gateway_count=0,
                    can_have_gateways=False,
                ),
                first=lambda: None,
            )

        def query(self, model):
            return _StubQuery()

        def add(self, obj) -> None:
            return None

        def commit(self) -> None:
            class _Orig(Exception):
                diag = SimpleNamespace(
                    constraint_name=(
                        "uq_devices_network_connection_external_id"
                    )
                )

            raise IntegrityError("stmt", {}, _Orig("duplicate"))

        def rollback(self) -> None:
            self.rolled_back = True

    db = _StubDb()
    payload = DeviceCreate(
        dev_eui="1122334455667788",
        app_id=app_id,
        join_eui="0011223344556677",
        app_key="00112233445566778899aabbccddeeff",
        device_profile_id=UUID(PROFILE_ID),
    )

    with pytest.raises(HTTPException) as exc_info:
        create_device(payload=payload, db=db, chirpstack=fake, principal=None)

    assert exc_info.value.status_code == 409
    assert exc_info.value.detail == "Device already exists!"
    assert fake.created != []
    assert fake.deleted == []
    assert db.rolled_back is True


def test_get_chirpstack_client_returns_singleton(monkeypatch):
    deps_module._build_chirpstack_client.cache_clear()
    constructed: list[tuple] = []

    class _FakeClient:
        def __init__(self, *args, **kwargs) -> None:
            constructed.append((args, kwargs))

        def close(self) -> None:
            return None

    monkeypatch.setattr(deps_module, "ChirpStackClient", _FakeClient)
    try:
        first = deps_module.get_chirpstack_client()
        second = deps_module.get_chirpstack_client()

        assert first is second
        assert len(constructed) == 1
    finally:
        deps_module._build_chirpstack_client.cache_clear()


def test_create_device_provisions_keys_in_chirpstack(chirpstack):
    tenant_id = chirpstack.create_tenant()
    app_id = chirpstack.create_application(tenant_id)

    client.post("/api/v1/devices", json=_payload(app_id))

    assert chirpstack.created_keys == [
        ("1122334455667788", "00112233445566778899aabbccddeeff")
    ]


def test_create_device_keys_failure_compensates_and_returns_502(chirpstack):
    tenant_id = chirpstack.create_tenant()
    app_id = chirpstack.create_application(tenant_id)
    chirpstack.keys_error = ExternalServiceError(
        "chirpstack", "create_device_keys", "boom"
    )

    response = client.post("/api/v1/devices", json=_payload(app_id))

    assert response.status_code == 502
    assert response.json() == {
        "detail": "Failed to provision device in ChirpStack: boom"
    }
    assert chirpstack.deleted == ["1122334455667788"]
    assert chirpstack.count_devices(UUID(app_id)) == 0


def test_create_device_unknown_device_profile_returns_400(chirpstack):
    tenant_id = chirpstack.create_tenant()
    app_id = chirpstack.create_application(tenant_id)
    chirpstack.profiles = []

    response = client.post("/api/v1/devices", json=_payload(app_id))

    assert response.status_code == 400
    assert response.json() == {
        "detail": "Device profile not found for this tenant!"
    }
    assert chirpstack.created == []
    assert chirpstack.count_devices(UUID(app_id)) == 0


def test_create_device_profile_lookup_failure_returns_502(chirpstack):
    tenant_id = chirpstack.create_tenant()
    app_id = chirpstack.create_application(tenant_id)
    chirpstack.profile_error = ExternalServiceError(
        "chirpstack", "list_device_profiles", "boom"
    )

    response = client.post("/api/v1/devices", json=_payload(app_id))

    assert response.status_code == 502
    assert response.json() == {
        "detail": "Failed to validate device profile in ChirpStack: boom"
    }
    assert chirpstack.created == []
    assert chirpstack.count_devices(UUID(app_id)) == 0


def test_list_devices_returns_only_devices_of_app(chirpstack):
    tenant_id = chirpstack.create_tenant()
    app_one = chirpstack.create_application(tenant_id, "App Um")
    app_two = chirpstack.create_application(tenant_id, "App Dois")

    device_one = client.post("/api/v1/devices", json=_payload(app_one)).json()
    device_two = client.post(
        "/api/v1/devices", json=_payload(app_one, dev_eui="2233445566778899")
    ).json()
    client.post(
        "/api/v1/devices", json=_payload(app_two, dev_eui="3344556677889900")
    )

    response = client.get("/api/v1/devices", params={"app_id": app_one})

    assert response.status_code == 200
    data = response.json()
    devices_by_id = {device["id"]: device for device in data}
    assert device_one["id"] in devices_by_id
    assert device_two["id"] in devices_by_id
    assert len(data) == 2


def test_list_devices_paginates_with_skip_and_limit(chirpstack):
    tenant_id = chirpstack.create_tenant()
    app_id = chirpstack.create_application(tenant_id)

    created = [
        client.post(
            "/api/v1/devices",
            json=_payload(app_id, dev_eui=eui),
        ).json()
        for eui in (
            "1122334455667788",
            "2233445566778899",
            "3344556677889900",
        )
    ]

    first_page = client.get(
        "/api/v1/devices", params={"app_id": app_id, "skip": 0, "limit": 2}
    )
    second_page = client.get(
        "/api/v1/devices", params={"app_id": app_id, "skip": 2, "limit": 2}
    )

    assert first_page.status_code == 200
    assert second_page.status_code == 200
    first_ids = {device["id"] for device in first_page.json()}
    second_ids = {device["id"] for device in second_page.json()}
    assert len(first_ids) == 2
    assert len(second_ids) == 1
    assert first_ids.isdisjoint(second_ids)
    assert first_ids | second_ids == {device["id"] for device in created}


@pytest.mark.parametrize(
    "params",
    [
        {"skip": -1},
        {"limit": 0},
        {"limit": 101},
    ],
)
def test_list_devices_rejects_invalid_pagination(chirpstack, params):
    tenant_id = chirpstack.create_tenant()
    app_id = chirpstack.create_application(tenant_id)

    response = client.get(
        "/api/v1/devices", params={"app_id": app_id, **params}
    )

    assert response.status_code == 422


def test_list_devices_in_empty_app_returns_empty_list(chirpstack):
    tenant_id = chirpstack.create_tenant()
    app_id = chirpstack.create_application(tenant_id)

    response = client.get("/api/v1/devices", params={"app_id": app_id})

    assert response.status_code == 200
    assert response.json() == []


def test_list_devices_in_non_existent_app_returns_404(chirpstack):
    fake_id = uuid4()

    response = client.get("/api/v1/devices", params={"app_id": str(fake_id)})

    assert response.status_code == 404
    assert response.json() == {"detail": "Application not found!"}


def test_delete_device_removes_it_and_propagates_to_chirpstack(chirpstack):
    tenant_id = chirpstack.create_tenant()
    app_id = chirpstack.create_application(tenant_id)
    created = client.post("/api/v1/devices", json=_payload(app_id)).json()

    response = client.delete(f"/api/v1/devices/{created['id']}")

    assert response.status_code == 204
    assert chirpstack.deleted == ["1122334455667788"]

    listing = client.get("/api/v1/devices", params={"app_id": app_id})
    assert listing.json() == []


def test_delete_non_existent_device_returns_404(chirpstack):
    fake_id = uuid4()

    response = client.delete(f"/api/v1/devices/{fake_id}")

    assert response.status_code == 404
    assert response.json() == {"detail": "Device not found!"}
    assert chirpstack.deleted == []


def test_delete_device_removes_local_even_when_chirpstack_fails(chirpstack):
    tenant_id = chirpstack.create_tenant()
    app_id = chirpstack.create_application(tenant_id)
    created = client.post("/api/v1/devices", json=_payload(app_id)).json()
    chirpstack.error = ExternalServiceError(
        "chirpstack", "delete_device", "boom"
    )

    response = client.delete(f"/api/v1/devices/{created['id']}")

    assert response.status_code == 204
    assert chirpstack.count_devices(UUID(app_id)) == 0
    assert chirpstack.deleted == []


def test_update_device_nickname(chirpstack):
    tenant_id = chirpstack.create_tenant()
    app_id = chirpstack.create_application(tenant_id)
    created = client.post("/api/v1/devices", json=_payload(app_id)).json()

    response = client.patch(
        f"/api/v1/devices/{created['id']}", json={"nickname": "Bomba 1"}
    )

    assert response.status_code == 200
    assert response.json()["nickname"] == "Bomba 1"


def test_update_device_clears_nickname_with_null(chirpstack):
    tenant_id = chirpstack.create_tenant()
    app_id = chirpstack.create_application(tenant_id)
    created = client.post(
        "/api/v1/devices", json=_payload(app_id, nickname="Bomba 1")
    ).json()

    response = client.patch(
        f"/api/v1/devices/{created['id']}", json={"nickname": None}
    )

    assert response.status_code == 200
    assert response.json()["nickname"] is None


def test_update_device_without_nickname_leaves_it_unchanged(chirpstack):
    tenant_id = chirpstack.create_tenant()
    app_id = chirpstack.create_application(tenant_id)
    created = client.post(
        "/api/v1/devices", json=_payload(app_id, nickname="Bomba 1")
    ).json()

    response = client.patch(f"/api/v1/devices/{created['id']}", json={})

    assert response.status_code == 200
    assert response.json()["nickname"] == "Bomba 1"


def test_update_device_not_found_returns_404(chirpstack):
    response = client.patch(
        f"/api/v1/devices/{uuid4()}", json={"nickname": "x"}
    )

    assert response.status_code == 404
    assert response.json() == {"detail": "Device not found!"}


def test_update_device_nickname_too_long_returns_422(chirpstack):
    tenant_id = chirpstack.create_tenant()
    app_id = chirpstack.create_application(tenant_id)
    created = client.post("/api/v1/devices", json=_payload(app_id)).json()

    response = client.patch(
        f"/api/v1/devices/{created['id']}", json={"nickname": "a" * 51}
    )

    assert response.status_code == 422


def test_update_device_nickname_strips_before_length_check(chirpstack):
    tenant_id = chirpstack.create_tenant()
    app_id = chirpstack.create_application(tenant_id)
    created = client.post("/api/v1/devices", json=_payload(app_id)).json()

    response = client.patch(
        f"/api/v1/devices/{created['id']}", json={"nickname": "  " + "a" * 50}
    )

    assert response.status_code == 200
    assert response.json()["nickname"] == "a" * 50


def test_device_admin_claim_can_update_device(chirpstack, jwt_private_key):
    tenant_id = chirpstack.create_tenant()
    app_id = chirpstack.create_application(tenant_id)
    created = client.post("/api/v1/devices", json=_payload(app_id)).json()

    response = client.patch(
        f"/api/v1/devices/{created['id']}",
        headers=_jwt_headers(
            jwt_private_key,
            tenant_id,
            permissions=[f"device:{tenant_id}:create"],
        ),
        json={"nickname": "Sensor do device admin"},
    )

    assert response.status_code == 200
    assert response.json()["nickname"] == "Sensor do device admin"


def test_member_without_device_permission_cannot_create_device(
    chirpstack, jwt_private_key
):
    tenant_id = chirpstack.create_tenant()
    app_id = chirpstack.create_application(tenant_id)

    response = client.post(
        "/api/v1/devices",
        headers=_jwt_headers(
            jwt_private_key,
            tenant_id,
            permissions=[f"tenant:{tenant_id}:read"],
        ),
        json=_payload(app_id),
    )

    assert response.status_code == 403
    assert response.json() == {"detail": "Tenant admin privileges required"}
    assert chirpstack.created == []


def test_member_cannot_list_devices_of_other_tenant(
    chirpstack, jwt_private_key
):
    tenant_a = chirpstack.create_tenant("Tenant A")
    tenant_b = chirpstack.create_tenant("Tenant B")
    application_b = chirpstack.create_application(tenant_b, "App B")

    response = client.get(
        "/api/v1/devices",
        params={"app_id": application_b},
        headers=_jwt_headers(jwt_private_key, tenant_a),
    )

    assert response.status_code == 403
    assert response.json() == {"detail": "Tenant access denied"}


def test_member_cannot_create_device_in_other_tenant(
    chirpstack, jwt_private_key
):
    tenant_a = chirpstack.create_tenant("Tenant A")
    tenant_b = chirpstack.create_tenant("Tenant B")
    application_b = chirpstack.create_application(tenant_b, "App B")

    response = client.post(
        "/api/v1/devices",
        headers=_jwt_headers(jwt_private_key, tenant_a),
        json=_payload(application_b),
    )

    assert response.status_code == 403
    assert response.json() == {"detail": "Tenant access denied"}
    assert chirpstack.created == []


def test_member_cannot_delete_device_in_other_tenant(
    chirpstack, jwt_private_key
):
    tenant_a = chirpstack.create_tenant("Tenant A")
    tenant_b = chirpstack.create_tenant("Tenant B")
    application_b = chirpstack.create_application(tenant_b, "App B")
    created = client.post(
        "/api/v1/devices", json=_payload(application_b)
    ).json()

    response = client.delete(
        f"/api/v1/devices/{created['id']}",
        headers=_jwt_headers(jwt_private_key, tenant_a),
    )

    assert response.status_code == 403
    assert response.json() == {"detail": "Tenant access denied"}
    assert chirpstack.count_devices(UUID(application_b)) == 1


def test_device_write_claim_without_tenant_read_cannot_list_devices(
    chirpstack, jwt_private_key
):
    tenant_id = chirpstack.create_tenant()
    application_id = chirpstack.create_application(tenant_id)

    response = client.get(
        "/api/v1/devices",
        params={"app_id": application_id},
        headers=_jwt_headers(
            jwt_private_key,
            tenant_id,
            permissions=[f"device:{tenant_id}:create"],
        ),
    )

    assert response.status_code == 403
    assert response.json() == {"detail": "Tenant access denied"}


def test_device_admin_claim_alone_can_create_device(
    chirpstack, jwt_private_key
):
    tenant_id = chirpstack.create_tenant()
    application_id = chirpstack.create_application(tenant_id)

    response = client.post(
        "/api/v1/devices",
        headers=_jwt_headers(
            jwt_private_key,
            tenant_id,
            permissions=[f"device:{tenant_id}:create"],
        ),
        json=_payload(application_id),
    )

    assert response.status_code == 201
    assert response.json()["app_id"] == application_id


def test_devices_without_credentials_returns_401(chirpstack):
    tenant_id = chirpstack.create_tenant()
    application_id = chirpstack.create_application(tenant_id)

    response = client.get(
        "/api/v1/devices",
        params={"app_id": application_id},
        headers={"X-Service-Token": ""},
    )

    assert response.status_code == 401
    assert response.json() == {"detail": "Could not validate credentials"}


def test_devices_invalid_jwt_does_not_fall_back_to_service_token(
    chirpstack,
):
    tenant_id = chirpstack.create_tenant()
    application_id = chirpstack.create_application(tenant_id)

    response = client.get(
        "/api/v1/devices",
        params={"app_id": application_id},
        headers={
            "Authorization": "Bearer not-a-jwt",
            "X-Service-Token": SERVICE_TOKEN,
        },
    )

    assert response.status_code == 401
    assert response.json() == {"detail": "Could not validate credentials"}
