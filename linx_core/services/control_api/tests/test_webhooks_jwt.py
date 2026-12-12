"""Rotas JWT de configuração de webhooks (#367).

Cobrem o contrato usado pelo card de webhooks do frontend: segredo apenas na
criação, listagem mascarada, isolamento por app/tenant e exigência de JWT.
"""

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import jwt
from fastapi.testclient import TestClient
from linx_shared.auth import ACCESS_TOKEN_AUDIENCE, JWT_ISSUER
from linx_shared.models.application import Application
from linx_shared.models.tenant import Tenant
from linx_shared.models.webhook_delivery import WebhookDelivery
from linx_shared.models.webhook_endpoint import WebhookEndpoint
from sqlalchemy.orm import Session

from control_api.main import app

SERVICE_TOKEN = "test-service-token-0123456789abcdef"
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
    read: bool = False,
    write: bool = False,
) -> dict[str, str]:
    now = datetime.now(timezone.utc)
    permissions: list[str] = []
    if tenant_id is not None:
        if read:
            permissions.append(f"tenant:{tenant_id}:read")
        if write:
            permissions.append(f"tenant:{tenant_id}:admin")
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
        f"{application.id}/webhooks"
    )


def _create(client_, headers, tenant, application, **overrides):
    payload = {"url": "https://example.com/hook", "events": ["up"]}
    payload.update(overrides)
    response = client_.post(
        _path(tenant, application), headers=headers, json=payload
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_create_returns_secret_only_once(
    db_session: Session, jwt_private_key: str
):
    tenant, application = _tenant_app(db_session)
    headers = _headers(jwt_private_key, admin=True)

    created = _create(client, headers, tenant, application)

    assert created["url"] == "https://example.com/hook"
    assert created["events"] == ["up"]
    assert created["enabled"] is True
    assert created["application_id"] == str(application.id)
    assert created["secret"]

    listed = client.get(_path(tenant, application), headers=headers)
    assert listed.status_code == 200
    assert len(listed.json()) == 1
    assert "secret" not in listed.json()[0]


def test_list_masks_secret(db_session: Session, jwt_private_key: str):
    tenant, application = _tenant_app(db_session)
    headers = _headers(jwt_private_key, admin=True)
    _create(client, headers, tenant, application)

    response = client.get(_path(tenant, application), headers=headers)

    assert response.status_code == 200
    body = response.json()
    assert len(body) == 1
    assert "secret" not in body[0]
    assert set(body[0]) == {
        "id",
        "application_id",
        "url",
        "events",
        "enabled",
        "created_at",
        "updated_at",
    }


def test_member_cannot_create_but_can_list(
    db_session: Session, jwt_private_key: str
):
    tenant, application = _tenant_app(db_session)
    member = _headers(jwt_private_key, tenant_id=tenant.id, read=True)

    denied = client.post(
        _path(tenant, application),
        headers=member,
        json={"url": "https://example.com/hook", "events": ["up"]},
    )
    assert denied.status_code == 403
    assert denied.json() == {"detail": "Tenant admin privileges required"}

    listed = client.get(_path(tenant, application), headers=member)
    assert listed.status_code == 200


def test_app_from_other_tenant_is_404(
    db_session: Session, jwt_private_key: str
):
    tenant_a, application_a = _tenant_app(db_session, "Tenant A")
    _tenant_b, application_b = _tenant_app(db_session, "Tenant B")
    headers = _headers(jwt_private_key, admin=True)

    response = client.get(_path(tenant_a, application_b), headers=headers)

    assert response.status_code == 404
    assert response.json() == {"detail": "Application not found!"}


def test_patch_updates_fields_and_preserves_secret(
    db_session: Session, jwt_private_key: str
):
    tenant, application = _tenant_app(db_session)
    headers = _headers(jwt_private_key, admin=True)
    created = _create(client, headers, tenant, application)

    response = client.patch(
        f"{_path(tenant, application)}/{created['id']}",
        headers=headers,
        json={"url": "https://example.com/new", "enabled": False},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["url"] == "https://example.com/new"
    assert body["enabled"] is False
    assert "secret" not in body

    row = db_session.get(WebhookEndpoint, created["id"])
    assert row is not None
    assert row.secret == created["secret"].encode("utf-8")


def test_webhook_from_other_app_is_404(
    db_session: Session, jwt_private_key: str
):
    tenant, application_a = _tenant_app(db_session)
    application_b = Application(id=uuid4(), tenant_id=tenant.id, name="Outra")
    db_session.add(application_b)
    db_session.commit()
    headers = _headers(jwt_private_key, admin=True)
    created = _create(client, headers, tenant, application_a)

    targets = (
        ("patch", ""),
        ("delete", ""),
        ("get", "/deliveries"),
    )
    for method, suffix in targets:
        kwargs = {"json": {"enabled": False}} if method == "patch" else {}
        response = getattr(client, method)(
            f"{_path(tenant, application_b)}/{created['id']}{suffix}",
            headers=headers,
            **kwargs,
        )
        assert response.status_code == 404, method
        assert response.json() == {"detail": "Webhook not found!"}


def test_deliveries_isolated_by_app(db_session: Session, jwt_private_key: str):
    tenant, application_a = _tenant_app(db_session)
    application_b = Application(id=uuid4(), tenant_id=tenant.id, name="Outra")
    db_session.add(application_b)
    db_session.commit()
    headers = _headers(jwt_private_key, admin=True)

    hook_a = _create(client, headers, tenant, application_a)
    hook_b = _create(client, headers, tenant, application_b)

    db_session.add_all(
        [
            WebhookDelivery(
                webhook_id=hook_a["id"],
                application_id=application_a.id,
                event_id=uuid4(),
                event_type="up",
                status="delivered",
            ),
            WebhookDelivery(
                webhook_id=hook_b["id"],
                application_id=application_b.id,
                event_id=uuid4(),
                event_type="up",
                status="delivered",
            ),
        ]
    )
    db_session.commit()

    response = client.get(
        f"{_path(tenant, application_a)}/{hook_a['id']}/deliveries",
        headers=headers,
    )

    assert response.status_code == 200
    body = response.json()
    assert len(body) == 1
    assert body[0]["webhook_id"] == hook_a["id"]
    assert body[0]["application_id"] == str(application_a.id)


def test_jwt_is_required(db_session: Session, jwt_private_key: str):
    tenant, application = _tenant_app(db_session)

    missing = client.get(_path(tenant, application))
    assert missing.status_code == 401

    service_token = client.get(
        _path(tenant, application),
        headers={"X-Service-Token": SERVICE_TOKEN},
    )
    assert service_token.status_code == 401
