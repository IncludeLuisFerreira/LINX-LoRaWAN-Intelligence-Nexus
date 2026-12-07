import json
import logging
from collections.abc import Generator
from uuid import uuid4

import fakeredis
import pytest
from fastapi.testclient import TestClient
from linx_shared.models.tenant import Tenant
from linx_shared.models.tenant_user import TenantUser
from linx_shared.models.user import User
from redis.exceptions import RedisError
from sqlalchemy.orm import Session

from identity_api.main import app
from identity_api.redis_client import get_redis
from identity_api.security import create_access_token, hash_password
from tests.auth import AUTH

client = TestClient(app, headers=AUTH)
anonymous_client = TestClient(app)


@pytest.fixture
def fake_redis() -> Generator[fakeredis.FakeRedis, None, None]:
    fake = fakeredis.FakeRedis(decode_responses=True)

    def override() -> fakeredis.FakeRedis:
        return fake

    app.dependency_overrides[get_redis] = override
    yield fake
    app.dependency_overrides.pop(get_redis, None)
    fake.flushall()


def _create_tenant(db_session: Session) -> Tenant:
    tenant = Tenant(name="Tenant Convite", description="")
    db_session.add(tenant)
    db_session.commit()
    db_session.refresh(tenant)
    return tenant


def _create_user(
    db_session: Session, email: str, *, is_admin: bool = False
) -> User:
    user = User(
        email=email,
        password_hash=hash_password("secret12345"),
        is_admin=is_admin,
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    return user


def test_invite_persists_token_with_48h_ttl(
    db_session: Session, fake_redis: fakeredis.FakeRedis, caplog
) -> None:
    caplog.set_level(logging.INFO)
    tenant = _create_tenant(db_session)

    response = client.post(
        f"/api/v1/tenant/{tenant.id}/invite",
        json={"email": "New@Example.com", "role": "member"},
    )

    assert response.status_code == 201
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["Pragma"] == "no-cache"
    token = response.json()["invite_token"]
    assert token
    key = f"invite:{token}"
    raw = fake_redis.get(key)
    assert isinstance(raw, str)
    stored = json.loads(raw)
    assert stored == {
        "tenant_id": str(tenant.id),
        "email": "new@example.com",
        "role": "member",
    }
    ttl = fake_redis.ttl(key)
    assert isinstance(ttl, int)
    assert 172700 <= ttl <= 172800
    created = [
        record
        for record in caplog.records
        if record.getMessage().startswith("invite.created")
    ]
    assert created
    assert token not in caplog.text
    assert "new@example.com" not in caplog.text


def test_invite_returns_404_for_unknown_tenant(fake_redis) -> None:
    response = client.post(
        f"/api/v1/tenant/{uuid4()}/invite",
        json={"email": "user@example.com", "role": "member"},
    )

    assert response.status_code == 404
    assert fake_redis.keys("invite:*") == []


def test_invite_normalizes_whitespace_email(
    db_session: Session, fake_redis
) -> None:
    tenant = _create_tenant(db_session)

    response = client.post(
        f"/api/v1/tenant/{tenant.id}/invite",
        json={"email": " New@Example.com ", "role": "admin"},
    )

    assert response.status_code == 201
    token = response.json()["invite_token"]
    stored = json.loads(fake_redis.get(f"invite:{token}"))
    assert stored["email"] == "new@example.com"
    assert stored["role"] == "admin"


def test_invite_rejects_invalid_payload(
    db_session: Session, fake_redis
) -> None:
    tenant = _create_tenant(db_session)
    response = client.post(
        f"/api/v1/tenant/{tenant.id}/invite",
        json={"email": "not-an-email", "role": "owner"},
    )

    assert response.status_code == 422


def test_invite_rejects_invalid_uuid_path(fake_redis) -> None:
    response = client.post(
        "/api/v1/tenant/not-a-uuid/invite",
        json={"email": "user@example.com", "role": "member"},
    )

    assert response.status_code == 422
    assert response.json()["detail"]


def test_invite_requires_authentication(fake_redis) -> None:
    response = anonymous_client.post(
        f"/api/v1/tenant/{uuid4()}/invite",
        json={"email": "user@example.com", "role": "member"},
    )

    assert response.status_code == 401


def test_invite_rejects_non_admin_jwt(db_session: Session, fake_redis) -> None:
    member = _create_user(db_session, "member@example.com")
    tenant = _create_tenant(db_session)
    db_session.add(
        TenantUser(tenant_id=tenant.id, user_id=member.id, is_admin=False)
    )
    db_session.commit()
    token = create_access_token(member)

    response = client.post(
        f"/api/v1/tenant/{tenant.id}/invite",
        json={"email": "user@example.com", "role": "member"},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 403


def test_invite_accepts_tenant_admin_jwt(
    db_session: Session, fake_redis
) -> None:
    admin = _create_user(db_session, "tenant-admin@example.com")
    tenant = _create_tenant(db_session)
    db_session.add(
        TenantUser(tenant_id=tenant.id, user_id=admin.id, is_admin=True)
    )
    db_session.commit()
    token = create_access_token(admin)

    response = client.post(
        f"/api/v1/tenant/{tenant.id}/invite",
        json={"email": "user@example.com", "role": "member"},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 201


def test_invite_rejects_admin_of_other_tenant(
    db_session: Session, fake_redis
) -> None:
    admin = _create_user(db_session, "tenant-admin@example.com")
    own_tenant = _create_tenant(db_session)
    other_tenant = _create_tenant(db_session)
    db_session.add(
        TenantUser(tenant_id=own_tenant.id, user_id=admin.id, is_admin=True)
    )
    db_session.commit()
    token = create_access_token(admin)

    response = client.post(
        f"/api/v1/tenant/{other_tenant.id}/invite",
        json={"email": "user@example.com", "role": "member"},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 403


def test_invite_accepts_admin_jwt(db_session: Session, fake_redis) -> None:
    admin = _create_user(db_session, "admin@example.com", is_admin=True)
    tenant = _create_tenant(db_session)
    token = create_access_token(admin)

    response = client.post(
        f"/api/v1/tenant/{tenant.id}/invite",
        json={"email": "user@example.com", "role": "member"},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 201


def test_invite_returns_503_when_redis_is_down(
    db_session: Session,
) -> None:
    class BrokenRedis:
        def setex(self, *args, **kwargs):
            raise RedisError("redis down")

    app.dependency_overrides[get_redis] = lambda: BrokenRedis()
    try:
        tenant = _create_tenant(db_session)
        response = client.post(
            f"/api/v1/tenant/{tenant.id}/invite",
            json={"email": "user@example.com", "role": "member"},
        )
    finally:
        app.dependency_overrides.pop(get_redis, None)

    assert response.status_code == 503
    assert response.json() == {"detail": "Invite service unavailable"}
