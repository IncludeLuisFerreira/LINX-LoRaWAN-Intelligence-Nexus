from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from linx_shared.models.application import Application
from linx_shared.models.tenant import Tenant

from controle_api.dependencies import get_rule_sync_service
from controle_api.grpc_client import RuleSyncError
from controle_api.main import app
from controle_api.models import Rule
from controle_api.sync import RuleSyncService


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
    db_session, auth_headers, tenant_application
):
    tenant, application = tenant_application
    fake = FakeSyncClient()
    _override_sync(RuleSyncService(client=fake))
    try:
        with TestClient(app) as client:
            response = client.post(
                "/api/v1/rules",
                headers=auth_headers,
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
    db_session, auth_headers, tenant_application
):
    _, application = tenant_application
    _override_sync(ClaimedElsewhereSyncService())
    try:
        with TestClient(app) as client:
            response = client.post(
                "/api/v1/rules",
                headers=auth_headers,
                json=_payload(application.id),
            )
    finally:
        app.dependency_overrides.pop(get_rule_sync_service, None)

    assert response.status_code == 201
    assert response.json()["sync_status"] == "pending"


def test_create_rule_handles_unexpected_sync_exception(
    db_session, auth_headers, tenant_application
):
    _, application = tenant_application
    _override_sync(BrokenSyncService())
    try:
        with TestClient(app) as client:
            response = client.post(
                "/api/v1/rules",
                headers=auth_headers,
                json=_payload(application.id),
            )
    finally:
        app.dependency_overrides.pop(get_rule_sync_service, None)

    assert response.status_code == 201
    assert response.json()["sync_status"] == "pending"


def test_create_rule_returns_201_when_sync_fails(
    db_session, auth_headers, tenant_application
):
    _, application = tenant_application
    _override_sync(RuleSyncService(client=FakeSyncClient("gRPC indisponível")))
    try:
        with TestClient(app) as client:
            response = client.post(
                "/api/v1/rules",
                headers=auth_headers,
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
    db_session, auth_headers, tenant_application
):
    _, application = tenant_application
    response = TestClient(app).post(
        "/api/v1/rules",
        headers=auth_headers,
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
