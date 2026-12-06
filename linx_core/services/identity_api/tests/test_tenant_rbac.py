"""RBAC por tenant: membership, isolamento e claim ``permissions``."""

from collections.abc import Generator
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from linx_shared.models.application import Application
from linx_shared.models.device import Device
from linx_shared.models.tenant import Tenant
from linx_shared.models.tenant_user import TenantUser
from linx_shared.models.user import User
from sqlalchemy.orm import Session

from identity_api.dependencies import get_chirpstack_client
from identity_api.main import app
from identity_api.security import create_access_token
from tests.auth import AUTH
from tests.fakes import FakeChirpStackClient

client = TestClient(app)


@pytest.fixture(autouse=True)
def chirpstack() -> Generator[FakeChirpStackClient, None, None]:
    fake = FakeChirpStackClient()

    def override() -> FakeChirpStackClient:
        return fake

    app.dependency_overrides[get_chirpstack_client] = override
    yield fake
    app.dependency_overrides.pop(get_chirpstack_client, None)


def _create_user(
    db: Session, *, is_admin: bool = False, email: str | None = None
) -> User:
    user = User(
        email=email or f"user-{uuid4()}@example.com",
        password_hash="unused",
        is_admin=is_admin,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def _create_tenant(db: Session, name: str = "Tenant RBAC") -> Tenant:
    tenant = Tenant(name=name, description="")
    db.add(tenant)
    db.commit()
    db.refresh(tenant)
    return tenant


def _add_membership(
    db: Session,
    tenant: Tenant,
    user: User,
    *,
    is_admin: bool = False,
    is_device_admin: bool = False,
) -> TenantUser:
    membership = TenantUser(
        tenant_id=tenant.id,
        user_id=user.id,
        is_admin=is_admin,
        is_device_admin=is_device_admin,
    )
    db.add(membership)
    db.commit()
    return membership


def _auth(user: User, db: Session) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(user, db)}"}


def test_member_reads_own_tenant_and_gets_403_on_other(db_session: Session):
    member = _create_user(db_session)
    tenant_a = _create_tenant(db_session, "Tenant A")
    tenant_b = _create_tenant(db_session, "Tenant B")
    _add_membership(db_session, tenant_a, member)
    headers = _auth(member, db_session)

    assert (
        client.get(
            f"/api/v1/tenant/{tenant_a.id}", headers=headers
        ).status_code
        == 200
    )

    for method in ("get", "patch", "delete"):
        kwargs = {"json": {"name": "hijack"}} if method == "patch" else {}
        response = getattr(client, method)(
            f"/api/v1/tenant/{tenant_b.id}", headers=headers, **kwargs
        )
        assert response.status_code == 403, method
        assert response.json() == {"detail": "Tenant access denied"}

    listing = client.get("/api/v1/tenant", headers=headers)
    assert listing.status_code == 200
    assert {item["id"] for item in listing.json()} == {str(tenant_a.id)}


def test_member_cannot_write_own_tenant_without_tenant_admin(
    db_session: Session,
):
    member = _create_user(db_session)
    tenant = _create_tenant(db_session)
    _add_membership(db_session, tenant, member)
    headers = _auth(member, db_session)

    patch = client.patch(
        f"/api/v1/tenant/{tenant.id}",
        headers=headers,
        json={"name": "Novo nome"},
    )
    delete = client.delete(f"/api/v1/tenant/{tenant.id}", headers=headers)

    assert patch.status_code == 403
    assert patch.json() == {"detail": "Tenant admin privileges required"}
    assert delete.status_code == 403


def test_device_admin_can_update_device_but_not_tenant(db_session: Session):
    member = _create_user(db_session)
    tenant = _create_tenant(db_session)
    _add_membership(db_session, tenant, member, is_device_admin=True)
    application = Application(tenant_id=tenant.id, name="App Device Admin")
    db_session.add(application)
    db_session.commit()
    db_session.refresh(application)
    device = Device(
        dev_eui="0011223344556677",
        app_id=application.id,
        device_profile_id=uuid4(),
        join_eui="8899aabbccddeeff",
        app_key=b"encrypted-blob",
    )
    db_session.add(device)
    db_session.commit()
    db_session.refresh(device)
    headers = _auth(member, db_session)

    update = client.patch(
        f"/api/v1/devices/{device.id}",
        headers=headers,
        json={"nickname": "Sensor do device admin"},
    )
    tenant_update = client.patch(
        f"/api/v1/tenant/{tenant.id}",
        headers=headers,
        json={"name": "Não pode"},
    )

    assert update.status_code == 200
    assert update.json()["nickname"] == "Sensor do device admin"
    assert tenant_update.status_code == 403


def test_global_admin_accesses_any_tenant(db_session: Session):
    admin = _create_user(db_session, is_admin=True)
    tenant = _create_tenant(db_session)
    headers = _auth(admin, db_session)

    get_response = client.get(f"/api/v1/tenant/{tenant.id}", headers=headers)
    patch_response = client.patch(
        f"/api/v1/tenant/{tenant.id}",
        headers=headers,
        json={"name": "Admin atualizou"},
    )

    assert get_response.status_code == 200
    assert patch_response.status_code == 200
    assert patch_response.json()["name"] == "Admin atualizou"


def test_service_token_still_sees_all_tenants_and_creates(
    db_session: Session,
):
    tenant_a = _create_tenant(db_session, "Tenant A")
    tenant_b = _create_tenant(db_session, "Tenant B")

    listing = client.get("/api/v1/tenant", headers=AUTH)
    assert listing.status_code == 200
    assert {tenant_a.id, tenant_b.id} <= {
        UUID(item["id"]) for item in listing.json()
    }

    created = client.post(
        "/api/v1/tenant/", headers=AUTH, json={"name": "Tenant Serviço"}
    )
    assert created.status_code == 201
    assert db_session.get(Tenant, UUID(created.json()["id"])) is not None


def test_member_cannot_reach_application_or_devices_of_other_tenant(
    db_session: Session,
):
    member = _create_user(db_session)
    tenant_a = _create_tenant(db_session, "Tenant A")
    tenant_b = _create_tenant(db_session, "Tenant B")
    _add_membership(db_session, tenant_a, member)
    application_b = Application(tenant_id=tenant_b.id, name="App B")
    db_session.add(application_b)
    db_session.commit()
    db_session.refresh(application_b)
    headers = _auth(member, db_session)

    own = client.get(
        f"/api/v1/tenant/{tenant_a.id}/applications", headers=headers
    )
    other = client.get(
        f"/api/v1/tenant/{tenant_b.id}/applications", headers=headers
    )
    other_get = client.get(
        f"/api/v1/tenant/{tenant_b.id}/applications/{application_b.id}",
        headers=headers,
    )
    other_create = client.post(
        f"/api/v1/tenant/{tenant_b.id}/applications",
        headers=headers,
        json={"name": "Nova", "description": ""},
    )
    other_status = client.get(
        f"/api/v1/tenant/{tenant_b.id}/applications/{application_b.id}/status",
        headers=headers,
    )
    other_devices = client.get(
        "/api/v1/devices",
        headers=headers,
        params={"app_id": str(application_b.id)},
    )

    assert own.status_code == 200
    assert own.json() == []
    for response in (
        other,
        other_get,
        other_create,
        other_status,
        other_devices,
    ):
        assert response.status_code == 403
        assert response.json() == {"detail": "Tenant access denied"}

    service_view = client.get(
        f"/api/v1/tenant/{tenant_b.id}/applications", headers=AUTH
    )
    assert service_view.status_code == 200
    assert [item["id"] for item in service_view.json()] == [
        str(application_b.id)
    ]


def test_user_creating_tenant_becomes_tenant_admin(db_session: Session):
    member = _create_user(db_session)
    headers = _auth(member, db_session)

    response = client.post(
        "/api/v1/tenant/", headers=headers, json={"name": "Tenant Próprio"}
    )

    assert response.status_code == 201
    tenant_id = UUID(response.json()["id"])
    membership = db_session.get(TenantUser, (tenant_id, member.id))
    assert membership is not None
    assert membership.is_admin is True
    assert (
        client.get(f"/api/v1/tenant/{tenant_id}", headers=headers).status_code
        == 200
    )


def test_admin_manages_membership_and_member_gains_access(
    db_session: Session,
):
    admin = _create_user(db_session, is_admin=True)
    target = _create_user(db_session)
    tenant = _create_tenant(db_session)
    admin_headers = _auth(admin, db_session)
    target_headers = _auth(target, db_session)

    before = client.get(f"/api/v1/tenant/{tenant.id}", headers=target_headers)
    forbidden_create = client.post(
        f"/api/v1/tenant/{tenant.id}/members",
        headers=target_headers,
        json={"user_id": str(target.id)},
    )
    created = client.post(
        f"/api/v1/tenant/{tenant.id}/members",
        headers=admin_headers,
        json={"user_id": str(target.id), "is_device_admin": True},
    )
    listed = client.get(
        f"/api/v1/tenant/{tenant.id}/members", headers=admin_headers
    )
    after = client.get(f"/api/v1/tenant/{tenant.id}", headers=target_headers)
    removed = client.delete(
        f"/api/v1/tenant/{tenant.id}/members/{target.id}",
        headers=admin_headers,
    )
    after_removal = client.get(
        f"/api/v1/tenant/{tenant.id}", headers=target_headers
    )

    assert before.status_code == 403
    assert forbidden_create.status_code == 403
    assert created.status_code == 201
    assert created.json()["is_device_admin"] is True
    assert [item["user_id"] for item in listed.json()] == [str(target.id)]
    assert after.status_code == 200
    assert removed.status_code == 204
    assert after_removal.status_code == 403
