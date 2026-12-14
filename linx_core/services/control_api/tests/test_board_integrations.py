"""CRUD JWT de integrações de board IoT (#TBD)."""

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import jwt
from fastapi.testclient import TestClient
from linx_shared.auth import ACCESS_TOKEN_AUDIENCE, JWT_ISSUER
from linx_shared.models.application import Application
from linx_shared.models.tenant import Tenant
from sqlalchemy.orm import Session

from control_api.main import app

client = TestClient(app)


def _tenant_app(db: Session, name: str = "ACME") -> tuple[Tenant, Application]:
    tenant = Tenant(id=uuid4(), name=name)
    application = Application(id=uuid4(), tenant_id=tenant.id, name="Fábrica")
    db.add_all([tenant, application])
    db.commit()
    return tenant, application


def _headers(
    jwt_private_key: str,
    *,
    tenant_id=None,
    admin: bool = False,
) -> dict[str, str]:
    now = datetime.now(timezone.utc)
    permissions = (
        [f"tenant:{tenant_id}:admin"] if tenant_id is not None else []
    )
    token = jwt.encode(
        {
            "sub": str(uuid4()),
            "type": "access",
            "is_admin": admin,
            "permissions": permissions,
            "iss": JWT_ISSUER,
            "aud": ACCESS_TOKEN_AUDIENCE,
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=5)).timestamp()),
        },
        jwt_private_key,
        algorithm="RS256",
    )
    return {"Authorization": f"Bearer {token}"}


def _path(tenant: Tenant, application: Application) -> str:
    return (
        f"/api/v1/tenant/{tenant.id}/applications/"
        f"{application.id}/board-integrations"
    )


def test_create_masks_tokens_and_lists_device_euis(
    db_session, jwt_private_key
):
    tenant, application = _tenant_app(db_session)
    headers = _headers(jwt_private_key, tenant_id=tenant.id, admin=True)

    resp = client.post(
        _path(tenant, application),
        headers=headers,
        json={
            "kind": "thingsboard",
            "config": {"base_url": "https://tb.test", "mode": "device_token"},
            "credentials": {"device_tokens": {"aabbcc": "secret-token"}},
        },
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["has_credentials"] is True
    assert body["device_euis"] == ["aabbcc"]
    assert body["kind"] == "thingsboard"
    assert "secret-token" not in resp.text

    listing = client.get(_path(tenant, application), headers=headers)
    assert listing.status_code == 200, listing.text
    assert "secret-token" not in listing.text
    assert listing.json()[0]["has_credentials"] is True


def test_create_rejects_unknown_kind(db_session, jwt_private_key):
    tenant, application = _tenant_app(db_session)
    resp = client.post(
        _path(tenant, application),
        headers=_headers(jwt_private_key, tenant_id=tenant.id, admin=True),
        json={"kind": "other", "config": {}},
    )
    assert resp.status_code == 422


def test_other_tenant_gets_404(db_session, jwt_private_key):
    _, application = _tenant_app(db_session)
    resp = client.get(
        f"/api/v1/tenant/{uuid4()}/applications/{application.id}"
        "/board-integrations",
        headers=_headers(jwt_private_key, admin=True),
    )
    assert resp.status_code == 404


def test_duplicate_kind_conflicts(db_session, jwt_private_key):
    tenant, application = _tenant_app(db_session)
    headers = _headers(jwt_private_key, tenant_id=tenant.id, admin=True)
    payload = {"kind": "thingsboard", "config": {"base_url": "https://tb"}}

    assert (
        client.post(
            _path(tenant, application), headers=headers, json=payload
        ).status_code
        == 201
    )
    assert (
        client.post(
            _path(tenant, application), headers=headers, json=payload
        ).status_code
        == 409
    )


def test_patch_without_credentials_preserves_token(
    db_session, jwt_private_key
):
    tenant, application = _tenant_app(db_session)
    headers = _headers(jwt_private_key, tenant_id=tenant.id, admin=True)
    created = client.post(
        _path(tenant, application),
        headers=headers,
        json={
            "kind": "thingsboard",
            "config": {"base_url": "https://tb"},
            "credentials": {"device_tokens": {"aabbcc": "tok"}},
        },
    ).json()

    patched = client.patch(
        f"{_path(tenant, application)}/{created['id']}",
        headers=headers,
        json={"enabled": False},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["enabled"] is False
    assert patched.json()["has_credentials"] is True


def test_deliveries_accept_non_v4_event_id(db_session, jwt_private_key):
    from uuid import UUID, uuid5

    from linx_shared.models.board_delivery import BoardDelivery

    tenant, application = _tenant_app(db_session)
    headers = _headers(jwt_private_key, tenant_id=tenant.id, admin=True)
    created = client.post(
        _path(tenant, application),
        headers=headers,
        json={"kind": "thingsboard", "config": {"base_url": "https://tb"}},
    ).json()

    event_id = uuid5(UUID(int=0), "fallback-event")
    db_session.add(
        BoardDelivery(
            integration_id=UUID(created["id"]),
            application_id=application.id,
            event_id=event_id,
            event_type="up",
            status="success",
            attempts=1,
        )
    )
    db_session.commit()

    resp = client.get(
        f"{_path(tenant, application)}/{created['id']}/deliveries",
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()[0]["event_id"] == str(event_id)


def test_patch_merges_and_removes_device_tokens(db_session, jwt_private_key):
    tenant, application = _tenant_app(db_session)
    headers = _headers(jwt_private_key, tenant_id=tenant.id, admin=True)
    created = client.post(
        _path(tenant, application),
        headers=headers,
        json={
            "kind": "thingsboard",
            "config": {"base_url": "https://tb"},
            "credentials": {"device_tokens": {"a": "t1", "b": "t2"}},
        },
    ).json()
    url = f"{_path(tenant, application)}/{created['id']}"

    merged = client.patch(
        url,
        headers=headers,
        json={"credentials": {"device_tokens": {"b": "t2b", "c": "t3"}}},
    )
    assert merged.status_code == 200, merged.text
    assert merged.json()["device_euis"] == ["a", "b", "c"]

    removed = client.patch(
        url, headers=headers, json={"remove_device_euis": ["a"]}
    )
    assert removed.status_code == 200, removed.text
    assert removed.json()["device_euis"] == ["b", "c"]
    assert "t2b" not in removed.text and "t3" not in removed.text
