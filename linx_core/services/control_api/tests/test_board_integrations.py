"""CRUD JWT de integrações de board IoT (#TBD)."""

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import jwt
from fastapi.testclient import TestClient
from linx_shared.auth import ACCESS_TOKEN_AUDIENCE, JWT_ISSUER
from linx_shared.models.application import Application
from linx_shared.models.board_integration import BoardIntegration
from linx_shared.models.tenant import Tenant
from linx_shared.security.secrets import derive_app_service_token
from sqlalchemy import select
from sqlalchemy.orm import Session

from control_api.config import settings
from control_api.main import app
from control_api.telemetry_read_credentials import (
    decrypt_credentials,
    hash_read_token,
)

EDGE_HEADERS = {
    "X-Edge-Service-Token": settings.edge_service_token,
}


def _app_edge_headers(app_id) -> dict[str, str]:
    return {
        "X-Edge-Service-Token": derive_app_service_token(
            str(app_id), settings.app_service_token_pepper
        ),
        "X-Linx-App-Id": str(app_id),
    }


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
    assert body["endpoint_path"] == "/ext/telemetry"
    assert body["token"].startswith("linx_brd_")
    assert body["token_prefix"] == body["token"][:17]
    assert "token_hash" not in body
    assert "credentials" not in body
    assert "has_credentials" not in body
    assert "device_euis" not in body

    listing = client.get(_path(tenant, application), headers=headers)
    assert listing.status_code == 200, listing.text
    listed = listing.json()
    assert len(listed) == 1
    assert "token" not in listed[0]
    assert "token_hash" not in listed[0]
    assert "endpoint_path" not in listed[0]
    assert listed[0]["token_prefix"] == body["token_prefix"]

    integration = db_session.scalar(
        select(BoardIntegration).where(
            BoardIntegration.application_id == application.id
        )
    )
    assert integration is not None
    assert body["token"].encode() not in integration.credentials_encrypted
    stored = decrypt_credentials(integration.credentials_encrypted)
    assert stored == {
        "token_hash": hash_read_token(body["token"]),
        "token_prefix": body["token_prefix"],
    }
    assert "device_tokens" not in stored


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


def test_rotate_token_invalidates_previous_hash(db_session, jwt_private_key):
    tenant, application = _tenant_app(db_session)
    headers = _headers(jwt_private_key, tenant_id=tenant.id, admin=True)
    created = client.post(
        _path(tenant, application),
        headers=headers,
        json={"kind": "thingsboard"},
    ).json()
    url = f"{_path(tenant, application)}/{created['id']}"

    rotated = client.post(f"{url}/rotate-token", headers=headers)
    assert rotated.status_code == 200, rotated.text
    body = rotated.json()
    assert set(body) == {"token", "token_prefix", "endpoint_path"}
    assert body["token"].startswith("linx_brd_")
    assert body["token"] != created["token"]
    assert body["endpoint_path"] == "/ext/telemetry"
    assert body["token_prefix"] == body["token"][:17]

    listed = client.get(_path(tenant, application), headers=headers).json()
    assert listed[0]["token_prefix"] == body["token_prefix"]
    assert "token" not in listed[0]

    internal_url = (
        f"/internal/v1/applications/{application.id}"
        "/telemetry-read-credential"
    )
    synced = client.get(
        internal_url, headers=_app_edge_headers(application.id)
    )
    assert synced.status_code == 200, synced.text
    assert synced.json() == {
        "enabled": True,
        "token_hash": hash_read_token(body["token"]),
        "token_prefix": body["token_prefix"],
    }
    assert synced.json()["token_hash"] != hash_read_token(created["token"])


def test_internal_credential_route_scoped_to_header_app(
    db_session, jwt_private_key
):
    tenant, application = _tenant_app(db_session)
    _, other_application = _tenant_app(db_session, name="Other")
    headers = _headers(jwt_private_key, tenant_id=tenant.id, admin=True)
    created = client.post(
        _path(tenant, application),
        headers=headers,
        json={"kind": "thingsboard"},
    ).json()

    internal_url = (
        f"/internal/v1/applications/{application.id}"
        "/telemetry-read-credential"
    )
    own = client.get(internal_url, headers=_app_edge_headers(application.id))
    assert own.status_code == 200, own.text
    assert own.json()["token_hash"] == hash_read_token(created["token"])

    other = client.get(
        internal_url, headers=_app_edge_headers(other_application.id)
    )
    assert other.status_code == 404

    missing_header = client.get(internal_url, headers=EDGE_HEADERS)
    assert missing_header.status_code == 404

    random_app_id = uuid4()
    missing_app = client.get(
        f"/internal/v1/applications/{random_app_id}/telemetry-read-credential",
        headers=_app_edge_headers(random_app_id),
    )
    assert missing_app.status_code == 404

    unauthorized = client.get(
        internal_url,
        headers={"X-Linx-App-Id": str(application.id)},
    )
    assert unauthorized.status_code == 401


def test_internal_credential_route_disabled_and_missing_integration(
    db_session, jwt_private_key
):
    tenant, application = _tenant_app(db_session)
    headers = _headers(jwt_private_key, tenant_id=tenant.id, admin=True)
    internal_url = (
        f"/internal/v1/applications/{application.id}"
        "/telemetry-read-credential"
    )
    edge_headers = _app_edge_headers(application.id)

    absent = client.get(internal_url, headers=edge_headers)
    assert absent.status_code == 200, absent.text
    assert absent.json() == {
        "enabled": False,
        "token_hash": None,
        "token_prefix": None,
    }

    created = client.post(
        _path(tenant, application),
        headers=headers,
        json={"kind": "thingsboard"},
    ).json()
    url = f"{_path(tenant, application)}/{created['id']}"
    disabled = client.patch(url, headers=headers, json={"enabled": False})
    assert disabled.status_code == 200, disabled.text

    state = client.get(internal_url, headers=edge_headers)
    assert state.status_code == 200, state.text
    assert state.json()["enabled"] is False
    assert state.json()["token_hash"] == hash_read_token(created["token"])
