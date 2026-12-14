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


def test_create_returns_shell_integration(db_session, jwt_private_key):
    tenant, application = _tenant_app(db_session)
    headers = _headers(jwt_private_key, tenant_id=tenant.id, admin=True)

    resp = client.post(
        _path(tenant, application),
        headers=headers,
        json={"kind": "thingsboard"},
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["kind"] == "thingsboard"
    assert body["enabled"] is True
    assert body["config"] == {}
    assert "has_credentials" not in body
    assert "device_euis" not in body

    listing = client.get(_path(tenant, application), headers=headers)
    assert listing.status_code == 200, listing.text
    assert listing.json() == [body]


def test_create_rejects_outbound_fields(db_session, jwt_private_key):
    tenant, application = _tenant_app(db_session)
    headers = _headers(jwt_private_key, tenant_id=tenant.id, admin=True)
    for field, value in (
        ("config", {"base_url": "https://tb.test"}),
        ("credentials", {"device_tokens": {"aabbcc": "secret-token"}}),
    ):
        resp = client.post(
            _path(tenant, application),
            headers=headers,
            json={"kind": "thingsboard", field: value},
        )
        assert resp.status_code == 422, resp.text


def test_create_rejects_unknown_kind(db_session, jwt_private_key):
    tenant, application = _tenant_app(db_session)
    resp = client.post(
        _path(tenant, application),
        headers=_headers(jwt_private_key, tenant_id=tenant.id, admin=True),
        json={"kind": "other"},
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
    payload = {"kind": "thingsboard"}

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


def test_patch_enabled_and_rejects_outbound_fields(
    db_session, jwt_private_key
):
    tenant, application = _tenant_app(db_session)
    headers = _headers(jwt_private_key, tenant_id=tenant.id, admin=True)
    created = client.post(
        _path(tenant, application),
        headers=headers,
        json={"kind": "thingsboard"},
    ).json()
    url = f"{_path(tenant, application)}/{created['id']}"

    patched = client.patch(url, headers=headers, json={"enabled": False})
    assert patched.status_code == 200, patched.text
    assert patched.json()["enabled"] is False

    for field, value in (
        ("config", {"base_url": "https://tb.test"}),
        ("credentials", {"device_tokens": {"aabbcc": "tok"}}),
        ("remove_device_euis", ["aabbcc"]),
    ):
        resp = client.patch(url, headers=headers, json={field: value})
        assert resp.status_code == 422, resp.text


def test_delete_removes_integration_and_deliveries_route_is_gone(
    db_session, jwt_private_key
):
    tenant, application = _tenant_app(db_session)
    headers = _headers(jwt_private_key, tenant_id=tenant.id, admin=True)
    created = client.post(
        _path(tenant, application),
        headers=headers,
        json={"kind": "thingsboard"},
    ).json()
    url = f"{_path(tenant, application)}/{created['id']}"

    deliveries = client.get(f"{url}/deliveries", headers=headers)
    assert deliveries.status_code == 404

    removed = client.delete(url, headers=headers)
    assert removed.status_code == 204, removed.text
    assert client.get(_path(tenant, application), headers=headers).json() == []
