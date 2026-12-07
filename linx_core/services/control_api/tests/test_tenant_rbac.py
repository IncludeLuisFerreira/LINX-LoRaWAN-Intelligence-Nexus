"""RBAC por tenant no control_api: claims, isolamento e membership.

A autorização é stateless: o token carrega ``is_admin`` e ``permissions``.
Revogar membership vale no control_api só na próxima emissão/expiração do
access token (TTL de 15 min no identity_api).
"""

from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import jwt
import pytest
from fastapi.testclient import TestClient
from linx_shared.auth import ACCESS_TOKEN_AUDIENCE, JWT_ISSUER
from linx_shared.models.tenant import Tenant
from linx_shared.models.tenant_user import TenantUser
from linx_shared.models.user import User
from sqlalchemy.orm import Session

from control_api.dependencies import get_chirpstack_client
from control_api.main import app
from tests.fakes import FakeChirpStackClient

SERVICE_TOKEN = "test-service-token-0123456789abcdef"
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


def _auth(
    jwt_private_key: str,
    user: User | None,
    *,
    permissions: list[str] | None = None,
    is_admin: bool | None = None,
) -> dict[str, str]:
    now = datetime.now(timezone.utc)
    resolved_admin = (
        (bool(user.is_admin) if user is not None else False)
        if is_admin is None
        else is_admin
    )
    claims = {
        "sub": str(user.id) if user is not None else str(uuid4()),
        "type": "access",
        "is_admin": resolved_admin,
        "permissions": permissions or [],
        "iss": JWT_ISSUER,
        "aud": ACCESS_TOKEN_AUDIENCE,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=5)).timestamp()),
    }
    token = jwt.encode(claims, jwt_private_key, algorithm="RS256")
    return {"Authorization": f"Bearer {token}"}


def test_member_reads_own_tenant_and_gets_403_on_other(
    db_session: Session, jwt_private_key: str
):
    member = _create_user(db_session)
    tenant_a = _create_tenant(db_session, "Tenant A")
    tenant_b = _create_tenant(db_session, "Tenant B")
    _add_membership(db_session, tenant_a, member)
    headers = _auth(
        jwt_private_key,
        member,
        permissions=[f"tenant:{tenant_a.id}:read"],
    )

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
    db_session: Session, jwt_private_key: str
):
    member = _create_user(db_session)
    tenant = _create_tenant(db_session)
    _add_membership(db_session, tenant, member)
    headers = _auth(
        jwt_private_key,
        member,
        permissions=[f"tenant:{tenant.id}:read"],
    )

    patch = client.patch(
        f"/api/v1/tenant/{tenant.id}",
        headers=headers,
        json={"name": "Novo nome"},
    )
    delete = client.delete(f"/api/v1/tenant/{tenant.id}", headers=headers)

    assert patch.status_code == 403
    assert patch.json() == {"detail": "Tenant admin privileges required"}
    assert delete.status_code == 403


def test_device_admin_cannot_update_tenant(
    db_session: Session, jwt_private_key: str
):
    member = _create_user(db_session)
    tenant = _create_tenant(db_session)
    _add_membership(db_session, tenant, member, is_device_admin=True)
    headers = _auth(
        jwt_private_key,
        member,
        permissions=[
            f"tenant:{tenant.id}:read",
            f"device:{tenant.id}:create",
        ],
    )

    tenant_update = client.patch(
        f"/api/v1/tenant/{tenant.id}",
        headers=headers,
        json={"name": "Não pode"},
    )

    assert tenant_update.status_code == 403
    assert tenant_update.json() == {
        "detail": "Tenant admin privileges required"
    }


def test_tenant_admin_claim_can_update_own_tenant(
    db_session: Session, jwt_private_key: str
):
    member = _create_user(db_session)
    tenant = _create_tenant(db_session)
    _add_membership(db_session, tenant, member, is_admin=True)
    headers = _auth(
        jwt_private_key,
        member,
        permissions=[
            f"tenant:{tenant.id}:read",
            f"tenant:{tenant.id}:admin",
        ],
    )

    response = client.patch(
        f"/api/v1/tenant/{tenant.id}",
        headers=headers,
        json={"name": "Admin do tenant atualizou"},
    )

    assert response.status_code == 200
    assert response.json()["name"] == "Admin do tenant atualizou"


def test_global_admin_accesses_any_tenant(
    db_session: Session, jwt_private_key: str
):
    admin = _create_user(db_session, is_admin=True)
    tenant = _create_tenant(db_session)
    headers = _auth(jwt_private_key, admin, is_admin=True)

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
    service_headers = {"X-Service-Token": SERVICE_TOKEN}

    listing = client.get("/api/v1/tenant", headers=service_headers)
    assert listing.status_code == 200
    assert {tenant_a.id, tenant_b.id} <= {
        UUID(item["id"]) for item in listing.json()
    }

    created = client.post(
        "/api/v1/tenant/",
        headers=service_headers,
        json={"name": "Tenant Serviço"},
    )
    assert created.status_code == 201
    assert db_session.get(Tenant, UUID(created.json()["id"])) is not None


def test_user_creating_tenant_becomes_tenant_admin(
    db_session: Session, jwt_private_key: str
):
    member = _create_user(db_session)
    headers = _auth(jwt_private_key, member)

    response = client.post(
        "/api/v1/tenant/", headers=headers, json={"name": "Tenant Próprio"}
    )

    assert response.status_code == 201
    tenant_id = UUID(response.json()["id"])
    membership = db_session.get(TenantUser, (tenant_id, member.id))
    assert membership is not None
    assert membership.is_admin is True


def test_admin_manages_membership_and_token_grants_access(
    db_session: Session, jwt_private_key: str
):
    admin = _create_user(db_session, is_admin=True)
    target = _create_user(db_session)
    tenant = _create_tenant(db_session)
    admin_headers = _auth(jwt_private_key, admin, is_admin=True)
    without_membership = _auth(jwt_private_key, target)

    before = client.get(
        f"/api/v1/tenant/{tenant.id}", headers=without_membership
    )
    forbidden_create = client.post(
        f"/api/v1/tenant/{tenant.id}/members",
        headers=without_membership,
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
    with_membership = _auth(
        jwt_private_key,
        target,
        permissions=[f"tenant:{tenant.id}:read"],
    )
    after = client.get(f"/api/v1/tenant/{tenant.id}", headers=with_membership)
    removed = client.delete(
        f"/api/v1/tenant/{tenant.id}/members/{target.id}",
        headers=admin_headers,
    )
    after_removal_same_token = client.get(
        f"/api/v1/tenant/{tenant.id}", headers=with_membership
    )
    after_removal_new_token = client.get(
        f"/api/v1/tenant/{tenant.id}", headers=without_membership
    )

    assert before.status_code == 403
    assert forbidden_create.status_code == 403
    assert created.status_code == 201
    assert created.json()["is_device_admin"] is True
    assert [item["user_id"] for item in listed.json()] == [str(target.id)]
    assert after.status_code == 200
    assert removed.status_code == 204
    assert db_session.get(TenantUser, (tenant.id, target.id)) is None
    # A revogação só vale quando o token expira: o token antigo continua
    # autorizado, mas um token recém-emitido sem o vínculo recebe 403.
    assert after_removal_same_token.status_code == 200
    assert after_removal_new_token.status_code == 403


def test_tenant_admin_lists_own_members_with_email(
    db_session: Session, jwt_private_key: str
):
    admin = _create_user(db_session, email="tenant-admin@example.com")
    tenant = _create_tenant(db_session)
    _add_membership(db_session, tenant, admin, is_admin=True)
    headers = _auth(
        jwt_private_key,
        admin,
        permissions=[f"tenant:{tenant.id}:admin"],
    )

    response = client.get(
        f"/api/v1/tenant/{tenant.id}/members", headers=headers
    )

    assert response.status_code == 200
    assert response.json()[0]["user_id"] == str(admin.id)
    assert response.json()[0]["email"] == "tenant-admin@example.com"


def test_tenant_admin_cannot_list_other_tenant_members(
    db_session: Session, jwt_private_key: str
):
    admin = _create_user(db_session)
    tenant_a = _create_tenant(db_session, "Tenant A")
    tenant_b = _create_tenant(db_session, "Tenant B")
    _add_membership(db_session, tenant_a, admin, is_admin=True)
    headers = _auth(
        jwt_private_key,
        admin,
        permissions=[f"tenant:{tenant_a.id}:admin"],
    )

    response = client.get(
        f"/api/v1/tenant/{tenant_b.id}/members", headers=headers
    )

    assert response.status_code == 403
    assert response.json() == {"detail": "Tenant access denied"}


def test_tenant_admin_cannot_remove_last_admin(
    db_session: Session, jwt_private_key: str
):
    admin = _create_user(db_session)
    tenant = _create_tenant(db_session)
    _add_membership(db_session, tenant, admin, is_admin=True)
    headers = _auth(
        jwt_private_key,
        admin,
        permissions=[f"tenant:{tenant.id}:admin"],
    )

    response = client.delete(
        f"/api/v1/tenant/{tenant.id}/members/{admin.id}", headers=headers
    )

    assert response.status_code == 409
    assert response.json() == {"detail": "Tenant must keep at least one admin"}


def test_tenant_route_without_credentials_returns_401():
    response = TestClient(app).get("/api/v1/tenant")

    assert response.status_code == 401
    assert response.json() == {"detail": "Could not validate credentials"}
    assert response.headers["www-authenticate"] == "Bearer"
