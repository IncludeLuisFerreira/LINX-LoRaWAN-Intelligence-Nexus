from datetime import datetime, timedelta, timezone
from uuid import uuid4

import jwt
import pytest
from fastapi.testclient import TestClient
from linx_shared.auth import ACCESS_TOKEN_AUDIENCE, JWT_ISSUER
from linx_shared.models.application import Application
from linx_shared.models.tenant import Tenant
from linx_shared.models.tenant_user import TenantUser
from linx_shared.models.user import User

from control_api.dependencies import get_rule_sync_service
from control_api.grpc_client import RuleSyncError
from control_api.main import app
from control_api.models import (
    Alert,
    NotificationContact,
    Rule,
    RuleDeletion,
)
from control_api.sync import RuleSyncService


class FakeSyncClient:
    def __init__(self, error: str | None = None):
        self.error = error
        self.calls: list[object] = []

    def sync(self, rule, db):
        self.calls.append(rule.id)
        if self.error:
            raise RuleSyncError(self.error)


@pytest.fixture
def tenant_application(db_session):
    tenant = Tenant(id=uuid4(), name="ACME")
    application = Application(id=uuid4(), tenant_id=tenant.id, name="Fábrica")
    db_session.add_all([tenant, application])
    db_session.commit()
    return tenant, application


def _override_sync(service: RuleSyncService):
    app.dependency_overrides[get_rule_sync_service] = lambda: service


def _payload(application_id, **overrides):
    payload = {
        "application_id": str(application_id),
        "sensor_field": "temperatura",
        "operator": ">",
        "threshold": 40.0,
        "action_type": "downlink",
    }
    payload.update(overrides)
    return payload


def test_create_rule_requires_jwt(db_session):
    with TestClient(app) as client:
        response = client.post("/api/v1/rules", json=_payload(uuid4()))
    assert response.status_code == 401


def test_create_rule_persists_and_syncs(
    db_session, jwt_private_key, tenant_application
):
    tenant, application = tenant_application
    headers = _tenant_admin_headers(jwt_private_key, tenant.id)
    fake = FakeSyncClient()
    _override_sync(RuleSyncService(client=fake))
    try:
        with TestClient(app) as client:
            response = client.post(
                "/api/v1/rules",
                headers=headers,
                json=_payload(application.id),
            )
    finally:
        app.dependency_overrides.pop(get_rule_sync_service, None)

    assert response.status_code == 201
    body = response.json()
    assert body["tenant_id"] == str(tenant.id)
    assert body["application_id"] == str(application.id)
    assert body["sync_status"] == "synced"
    assert body["sync_attempts"] == 1

    rule = db_session.get(Rule, body["id"])
    assert rule is not None
    assert rule.tenant_id == tenant.id
    assert fake.calls == [rule.id]


class ClaimedElsewhereSyncService:
    def claim_rule(self, rule_id, session):
        return False

    def sync_rule(self, rule_id, session):
        raise AssertionError("sync_rule must not run when claim fails")


class BrokenSyncService:
    def claim_rule(self, rule_id, session):
        return True

    def sync_rule(self, rule_id, session):
        raise RuntimeError("boom")


def test_create_rule_does_not_duplicate_when_worker_claimed(
    db_session, jwt_private_key, tenant_application
):
    tenant, application = tenant_application
    headers = _tenant_admin_headers(jwt_private_key, tenant.id)
    _override_sync(ClaimedElsewhereSyncService())
    try:
        with TestClient(app) as client:
            response = client.post(
                "/api/v1/rules",
                headers=headers,
                json=_payload(application.id),
            )
    finally:
        app.dependency_overrides.pop(get_rule_sync_service, None)

    assert response.status_code == 201
    assert response.json()["sync_status"] == "pending"


def test_create_rule_handles_unexpected_sync_exception(
    db_session, jwt_private_key, tenant_application
):
    tenant, application = tenant_application
    headers = _tenant_admin_headers(jwt_private_key, tenant.id)
    _override_sync(BrokenSyncService())
    try:
        with TestClient(app) as client:
            response = client.post(
                "/api/v1/rules",
                headers=headers,
                json=_payload(application.id),
            )
    finally:
        app.dependency_overrides.pop(get_rule_sync_service, None)

    assert response.status_code == 201
    assert response.json()["sync_status"] == "pending"


def test_create_rule_returns_201_when_sync_fails(
    db_session, jwt_private_key, tenant_application
):
    tenant, application = tenant_application
    headers = _tenant_admin_headers(jwt_private_key, tenant.id)
    _override_sync(RuleSyncService(client=FakeSyncClient("gRPC indisponível")))
    try:
        with TestClient(app) as client:
            response = client.post(
                "/api/v1/rules",
                headers=headers,
                json=_payload(application.id),
            )
    finally:
        app.dependency_overrides.pop(get_rule_sync_service, None)

    assert response.status_code == 201
    body = response.json()
    assert body["sync_status"] == "pending"
    assert body["sync_attempts"] == 1
    rule = db_session.get(Rule, body["id"])
    assert rule is not None
    assert rule.last_sync_error == "gRPC indisponível"


def test_create_rule_rejects_tenant_mismatch(
    db_session, jwt_private_key, tenant_application
):
    tenant, application = tenant_application
    headers = _tenant_admin_headers(jwt_private_key, tenant.id)
    response = TestClient(app).post(
        "/api/v1/rules",
        headers=headers,
        json=_payload(application.id, tenant_id=str(uuid4())),
    )
    assert response.status_code == 422


def test_create_rule_unknown_application_returns_404(db_session, auth_headers):
    response = TestClient(app).post(
        "/api/v1/rules",
        headers=auth_headers,
        json=_payload(uuid4()),
    )
    assert response.status_code == 404


def test_create_rule_foreign_tenant_returns_403_and_does_not_persist(
    db_session, jwt_private_key, tenant_application
):
    tenant, _ = tenant_application
    other_tenant = Tenant(id=uuid4(), name="Outro")
    db_session.add(other_tenant)
    db_session.commit()
    other_app = Application(
        id=uuid4(), tenant_id=other_tenant.id, name="Outra"
    )
    db_session.add(other_app)
    db_session.commit()
    headers = _tenant_admin_headers(jwt_private_key, tenant.id)
    fake = FakeSyncClient()
    _override_sync(RuleSyncService(client=fake))
    try:
        with TestClient(app) as client:
            response = client.post(
                "/api/v1/rules",
                headers=headers,
                json=_payload(other_app.id),
            )
    finally:
        app.dependency_overrides.pop(get_rule_sync_service, None)

    assert response.status_code == 403
    assert response.json() == {"detail": "Tenant access denied"}
    assert db_session.query(Rule).count() == 0
    assert fake.calls == []


def test_create_rule_read_only_member_returns_403(
    db_session, jwt_private_key, tenant_application
):
    tenant, application = tenant_application
    headers = _jwt_headers(
        jwt_private_key,
        uuid4(),
        permissions=[f"tenant:{tenant.id}:read"],
    )
    fake = FakeSyncClient()
    _override_sync(RuleSyncService(client=fake))
    try:
        with TestClient(app) as client:
            response = client.post(
                "/api/v1/rules",
                headers=headers,
                json=_payload(application.id),
            )
    finally:
        app.dependency_overrides.pop(get_rule_sync_service, None)

    assert response.status_code == 403
    assert response.json() == {"detail": "Tenant admin privileges required"}
    assert db_session.query(Rule).count() == 0
    assert fake.calls == []


def test_create_rule_invalid_payload_returns_422(
    db_session, auth_headers, tenant_application
):
    _, application = tenant_application
    response = TestClient(app).post(
        "/api/v1/rules",
        headers=auth_headers,
        json=_payload(application.id, operator=">="),
    )
    assert response.status_code == 422


def _persist_rule(db_session, tenant, application):
    rule = Rule(
        tenant_id=tenant.id,
        application_id=application.id,
        sensor_field="temperatura",
        operator=">",
        threshold=40.0,
        action_type="downlink",
    )
    db_session.add(rule)
    db_session.commit()
    db_session.refresh(rule)
    return rule


def test_list_rules_requires_auth():
    with TestClient(app) as client:
        response = client.get("/api/v1/rules")
    assert response.status_code == 401


def test_list_rules_global_admin_sees_all(
    db_session, jwt_private_key, tenant_application
):
    tenant, application = tenant_application
    rule = _persist_rule(db_session, tenant, application)

    now = datetime.now(timezone.utc)
    token = jwt.encode(
        {
            "sub": str(uuid4()),
            "type": "access",
            "is_admin": True,
            "permissions": [],
            "iss": JWT_ISSUER,
            "aud": ACCESS_TOKEN_AUDIENCE,
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=5)).timestamp()),
        },
        jwt_private_key,
        algorithm="RS256",
    )

    with TestClient(app) as client:
        response = client.get(
            "/api/v1/rules", headers={"Authorization": f"Bearer {token}"}
        )

    assert response.status_code == 200
    assert str(rule.id) in [item["id"] for item in response.json()]


def test_list_rules_member_scoped_to_own_tenant(
    db_session, jwt_private_key, tenant_application
):
    tenant, application = tenant_application
    member = User(
        email=f"member-{uuid4()}@example.com",
        password_hash="unused",
        is_admin=False,
    )
    db_session.add(member)
    db_session.commit()
    db_session.refresh(member)
    db_session.add(TenantUser(tenant_id=tenant.id, user_id=member.id))
    db_session.commit()
    own = _persist_rule(db_session, tenant, application)

    other_tenant = Tenant(id=uuid4(), name="Outro")
    db_session.add(other_tenant)
    db_session.commit()
    other_app = Application(
        id=uuid4(), tenant_id=other_tenant.id, name="Outra"
    )
    db_session.add(other_app)
    db_session.commit()
    foreign = _persist_rule(db_session, other_tenant, other_app)

    now = datetime.now(timezone.utc)
    token = jwt.encode(
        {
            "sub": str(member.id),
            "type": "access",
            "is_admin": False,
            "permissions": [],
            "iss": JWT_ISSUER,
            "aud": ACCESS_TOKEN_AUDIENCE,
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=5)).timestamp()),
        },
        jwt_private_key,
        algorithm="RS256",
    )

    with TestClient(app) as client:
        response = client.get(
            "/api/v1/rules", headers={"Authorization": f"Bearer {token}"}
        )

    assert response.status_code == 200
    ids = {item["id"] for item in response.json()}
    assert str(own.id) in ids
    assert str(foreign.id) not in ids


def test_list_rules_user_without_membership_gets_403(db_session, auth_headers):
    with TestClient(app) as client:
        response = client.get("/api/v1/rules", headers=auth_headers)
    assert response.status_code == 403


def _jwt_headers(
    jwt_private_key, subject, *, is_admin=False, permissions=None
):
    now = datetime.now(timezone.utc)
    token = jwt.encode(
        {
            "sub": str(subject),
            "type": "access",
            "is_admin": is_admin,
            "permissions": permissions or [],
            "iss": JWT_ISSUER,
            "aud": ACCESS_TOKEN_AUDIENCE,
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=5)).timestamp()),
        },
        jwt_private_key,
        algorithm="RS256",
    )
    return {"Authorization": f"Bearer {token}"}


def _tenant_admin_headers(jwt_private_key, tenant_id):
    return _jwt_headers(
        jwt_private_key,
        uuid4(),
        permissions=[
            f"tenant:{tenant_id}:read",
            f"tenant:{tenant_id}:admin",
        ],
    )


def _member_headers(db_session, tenant, jwt_private_key):
    member = User(
        email=f"member-{uuid4()}@example.com",
        password_hash="unused",
        is_admin=False,
    )
    db_session.add(member)
    db_session.commit()
    db_session.refresh(member)
    db_session.add(TenantUser(tenant_id=tenant.id, user_id=member.id))
    db_session.commit()
    return _jwt_headers(jwt_private_key, member.id)


def test_update_rule_requires_auth(db_session, tenant_application):
    tenant, application = tenant_application
    rule = _persist_rule(db_session, tenant, application)

    with TestClient(app) as client:
        response = client.patch(
            f"/api/v1/rules/{rule.id}", json={"threshold": 50.0}
        )

    assert response.status_code == 401


def test_update_rule_persists_and_resyncs(
    db_session, jwt_private_key, tenant_application
):
    tenant, application = tenant_application
    rule = _persist_rule(db_session, tenant, application)
    headers = _member_headers(db_session, tenant, jwt_private_key)
    fake = FakeSyncClient()
    _override_sync(RuleSyncService(client=fake))
    try:
        with TestClient(app) as client:
            response = client.patch(
                f"/api/v1/rules/{rule.id}",
                headers=headers,
                json={
                    "sensor_field": " umidade ",
                    "operator": "<",
                    "threshold": 30.0,
                    "action_type": "email",
                },
            )
    finally:
        app.dependency_overrides.pop(get_rule_sync_service, None)

    assert response.status_code == 200
    body = response.json()
    assert body["sensor_field"] == "umidade"
    assert body["operator"] == "<"
    assert body["threshold"] == 30.0
    assert body["action_type"] == "email"
    assert body["sync_status"] == "synced"
    assert fake.calls == [rule.id]


def test_update_rule_unknown_id_returns_404(db_session, auth_headers):
    with TestClient(app) as client:
        response = client.patch(
            f"/api/v1/rules/{uuid4()}",
            headers=auth_headers,
            json={"threshold": 1.0},
        )
    assert response.status_code == 404


def test_update_rule_foreign_tenant_returns_403(
    db_session, jwt_private_key, tenant_application
):
    tenant, _ = tenant_application
    headers = _member_headers(db_session, tenant, jwt_private_key)

    other_tenant = Tenant(id=uuid4(), name="Outro")
    db_session.add(other_tenant)
    db_session.commit()
    other_app = Application(
        id=uuid4(), tenant_id=other_tenant.id, name="Outra"
    )
    db_session.add(other_app)
    db_session.commit()
    rule = _persist_rule(db_session, other_tenant, other_app)

    with TestClient(app) as client:
        response = client.patch(
            f"/api/v1/rules/{rule.id}",
            headers=headers,
            json={"threshold": 1.0},
        )

    assert response.status_code == 403


def test_update_rule_invalid_payload_returns_422(
    db_session, jwt_private_key, tenant_application
):
    tenant, application = tenant_application
    rule = _persist_rule(db_session, tenant, application)
    headers = _member_headers(db_session, tenant, jwt_private_key)

    with TestClient(app) as client:
        response = client.patch(
            f"/api/v1/rules/{rule.id}",
            headers=headers,
            json={"operator": ">="},
        )

    assert response.status_code == 422


def test_delete_rule_removes_rule_and_alerts(
    db_session, jwt_private_key, tenant_application
):
    tenant, application = tenant_application
    rule = _persist_rule(db_session, tenant, application)
    alert = Alert(rule_id=rule.id, dev_eui="aabbccddeeff0011", message="x")
    db_session.add(alert)
    db_session.commit()
    rule_id, alert_id = rule.id, alert.id
    headers = _member_headers(db_session, tenant, jwt_private_key)

    with TestClient(app) as client:
        response = client.delete(f"/api/v1/rules/{rule_id}", headers=headers)

    assert response.status_code == 204
    db_session.expire_all()
    assert db_session.get(Rule, rule_id) is None
    assert db_session.get(Alert, alert_id) is None


def test_delete_rule_unknown_id_returns_404(db_session, auth_headers):
    with TestClient(app) as client:
        response = client.delete(
            f"/api/v1/rules/{uuid4()}", headers=auth_headers
        )
    assert response.status_code == 404


def test_delete_rule_foreign_tenant_returns_403(
    db_session, jwt_private_key, tenant_application
):
    tenant, _ = tenant_application
    headers = _member_headers(db_session, tenant, jwt_private_key)

    other_tenant = Tenant(id=uuid4(), name="Outro")
    db_session.add(other_tenant)
    db_session.commit()
    other_app = Application(
        id=uuid4(), tenant_id=other_tenant.id, name="Outra"
    )
    db_session.add(other_app)
    db_session.commit()
    rule = _persist_rule(db_session, other_tenant, other_app)

    with TestClient(app) as client:
        response = client.delete(f"/api/v1/rules/{rule.id}", headers=headers)

    assert response.status_code == 403


class FakeDeletionSyncClient:
    def __init__(self, error: str | None = None):
        self.error = error
        self.calls: list[tuple[object, object]] = []

    def sync(self, rule, db):
        raise AssertionError("sync must not run on delete")

    def delete(self, rule_id, application_id, db):
        self.calls.append((rule_id, application_id))
        if self.error:
            raise RuleSyncError(self.error)


def test_delete_rule_syncs_remote_and_clears_outbox(
    db_session, jwt_private_key, tenant_application
):
    tenant, application = tenant_application
    rule = _persist_rule(db_session, tenant, application)
    headers = _member_headers(db_session, tenant, jwt_private_key)
    fake = FakeDeletionSyncClient()
    _override_sync(RuleSyncService(client=fake))
    try:
        with TestClient(app) as client:
            response = client.delete(
                f"/api/v1/rules/{rule.id}", headers=headers
            )
    finally:
        app.dependency_overrides.pop(get_rule_sync_service, None)

    assert response.status_code == 204
    assert db_session.get(Rule, rule.id) is None
    assert fake.calls == [(rule.id, application.id)]
    assert db_session.query(RuleDeletion).all() == []


def test_delete_rule_keeps_outbox_when_remote_fails(
    db_session, jwt_private_key, tenant_application
):
    tenant, application = tenant_application
    rule = _persist_rule(db_session, tenant, application)
    headers = _member_headers(db_session, tenant, jwt_private_key)
    _override_sync(
        RuleSyncService(client=FakeDeletionSyncClient("agente offline"))
    )
    try:
        with TestClient(app) as client:
            response = client.delete(
                f"/api/v1/rules/{rule.id}", headers=headers
            )
    finally:
        app.dependency_overrides.pop(get_rule_sync_service, None)

    assert response.status_code == 204
    assert db_session.get(Rule, rule.id) is None
    deletion = db_session.query(RuleDeletion).one()
    assert deletion.rule_id == rule.id
    assert deletion.application_id == application.id
    assert deletion.attempts == 1
    assert deletion.last_error == "agente offline"


def _admin_headers(jwt_private_key):
    return _jwt_headers(jwt_private_key, uuid4(), is_admin=True)


def test_notification_contacts_crud(
    db_session, jwt_private_key, tenant_application
):
    _, application = tenant_application
    headers = _admin_headers(jwt_private_key)
    base = f"/api/v1/applications/{application.id}/notification-contacts"

    with TestClient(app) as client:
        created = client.post(
            base,
            headers=headers,
            json={
                "channel": "email",
                "label": "Ops",
                "value": "ops@example.com",
            },
        )
        assert created.status_code == 201
        contact_id = created.json()["id"]

        listed = client.get(base, headers=headers)
        assert [c["value"] for c in listed.json()] == ["ops@example.com"]

        updated = client.patch(
            f"{base}/{contact_id}",
            headers=headers,
            json={"label": "Operação"},
        )
        assert updated.status_code == 200
        assert updated.json()["label"] == "Operação"

        deleted = client.delete(f"{base}/{contact_id}", headers=headers)
        assert deleted.status_code == 204
        assert client.get(base, headers=headers).json() == []


def test_notification_contact_rejects_invalid_email(
    db_session, jwt_private_key, tenant_application
):
    _, application = tenant_application
    headers = _admin_headers(jwt_private_key)
    with TestClient(app) as client:
        response = client.post(
            f"/api/v1/applications/{application.id}/notification-contacts",
            headers=headers,
            json={"channel": "email", "value": "not-an-email"},
        )
    assert response.status_code == 422


def test_create_rule_links_notification_contacts(
    db_session, jwt_private_key, tenant_application
):
    tenant, application = tenant_application
    contact = NotificationContact(
        tenant_id=tenant.id,
        application_id=application.id,
        channel="email",
        label="Ops",
        value="ops@example.com",
    )
    db_session.add(contact)
    db_session.commit()
    db_session.refresh(contact)
    headers = _admin_headers(jwt_private_key)
    payload = _payload(
        application.id, notification_contact_ids=[str(contact.id)]
    )

    with TestClient(app) as client:
        response = client.post("/api/v1/rules", headers=headers, json=payload)

    assert response.status_code == 201
    body = response.json()
    assert [c["value"] for c in body["notification_contacts"]] == [
        "ops@example.com"
    ]


def test_create_rule_rejects_foreign_notification_contact(
    db_session, jwt_private_key, tenant_application
):
    _, application = tenant_application
    other_tenant = Tenant(id=uuid4(), name="Outro")
    db_session.add(other_tenant)
    db_session.commit()
    other_app = Application(
        id=uuid4(), tenant_id=other_tenant.id, name="Outra"
    )
    db_session.add(other_app)
    db_session.commit()
    contact = NotificationContact(
        tenant_id=other_tenant.id,
        application_id=other_app.id,
        channel="telegram",
        value="123",
    )
    db_session.add(contact)
    db_session.commit()
    db_session.refresh(contact)
    headers = _admin_headers(jwt_private_key)
    payload = _payload(
        application.id, notification_contact_ids=[str(contact.id)]
    )

    with TestClient(app) as client:
        response = client.post("/api/v1/rules", headers=headers, json=payload)

    assert response.status_code == 422
