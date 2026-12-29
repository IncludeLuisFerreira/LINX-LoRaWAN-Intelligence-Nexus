"""Testes de onboarding self-service SaaS / Infra (#458)."""

from __future__ import annotations

import importlib
import json
import sys
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import jwt
import pytest
from chirpstack_api import api
from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient
from linx_shared.auth import ACCESS_TOKEN_AUDIENCE, JWT_ISSUER
from linx_shared.core.exceptions import ExternalServiceError
from linx_shared.models.api_credential import ApiCredential
from linx_shared.models.application import Application
from linx_shared.models.device import Device
from linx_shared.models.job import Job
from linx_shared.models.network_connection import NetworkConnection
from linx_shared.models.tenant import Tenant
from linx_shared.models.tenant_quota import TenantQuota
from linx_shared.models.tenant_user import TenantUser
from linx_shared.models.user import User
from linx_shared.plan_catalog import quota_seed_for_plan
from linx_shared.security.secrets import derive_app_service_token
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from control_api.config import settings
from control_api.dependencies import (
    get_canonical_publisher,
    get_chirpstack_client,
    get_rule_sync_service,
)
from control_api.main import app
from control_api.models import AuditLog, Rule
from control_api.routes import webhooks as webhooks_routes
from control_api.services import audit_service
from tests.fakes import FakeChirpStackClient

SERVICE_TOKEN = "test-service-token-0123456789abcdef"
ONBOARDING_URL = "/api/v1/onboarding/infra"
PROFILE_ID = "11111111-1111-4111-8111-111111111111"
client = TestClient(app)


@pytest.fixture(autouse=True)
def chirpstack():
    fake = FakeChirpStackClient()

    app.dependency_overrides[get_chirpstack_client] = lambda: fake
    yield fake
    app.dependency_overrides.pop(get_chirpstack_client, None)


@pytest.fixture(autouse=True)
def _audit_own_session(monkeypatch):
    def factory() -> Session:
        from linx_shared.db.base import engine

        return Session(bind=engine)

    monkeypatch.setattr(audit_service, "_session_factory", factory)
    from linx_shared.db.base import engine

    with engine.begin() as conn:
        conn.execute(text("DELETE FROM audit_log"))
    yield
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM audit_log"))


def _tenant(db: Session, **kwargs) -> Tenant:
    tenant = Tenant(
        id=uuid.uuid4(),
        name=f"tenant-{uuid.uuid4().hex[:8]}",
        **kwargs,
    )
    db.add(tenant)
    db.commit()
    return tenant


def _user(db: Session) -> User:
    user = User(
        id=uuid.uuid4(),
        email=f"owner-{uuid.uuid4().hex[:8]}@example.com",
        password_hash="x",
    )
    db.add(user)
    db.commit()
    return user


def _jwt_headers(
    private_key: str,
    tenant_id: uuid.UUID | None = None,
    *,
    sub: uuid.UUID | None = None,
    permissions: list[str] | None = None,
    is_admin: bool = False,
) -> dict[str, str]:
    now = datetime.now(timezone.utc)
    token = jwt.encode(
        {
            "sub": str(sub or uuid.uuid4()),
            "type": "access",
            "is_admin": is_admin,
            "permissions": (
                permissions
                if permissions is not None
                else ([f"tenant:{tenant_id}:admin"] if tenant_id else [])
            ),
            "iss": JWT_ISSUER,
            "aud": ACCESS_TOKEN_AUDIENCE,
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=10)).timestamp()),
        },
        private_key,
        algorithm="RS256",
    )
    return {"Authorization": f"Bearer {token}"}


def _member_headers(
    db: Session,
    tenant_id: uuid.UUID,
    private_key: str,
) -> dict[str, str]:
    user = _user(db)
    db.add(TenantUser(tenant_id=tenant_id, user_id=user.id, is_admin=True))
    db.commit()
    return _jwt_headers(
        private_key,
        tenant_id,
        sub=user.id,
        permissions=[f"tenant:{tenant_id}:admin"],
    )


def _payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "tenant": {
            "name": f"Infra {uuid.uuid4().hex[:8]}",
            "description": "sensores de solo",
        },
        "modality": "infra",
        "plan": "free",
        "application": {"name": "Fábrica Infra", "description": "sensores"},
        "credential": {
            "name": "Integração",
            "scopes": ["apps:read", "telemetry:read", "webhooks:write"],
        },
    }
    payload.update(overrides)
    if "tenant_id" in overrides and "tenant" not in overrides:
        payload.pop("tenant", None)
    if "tenant" in overrides and overrides["tenant"] is None:
        payload.pop("tenant", None)
    return payload


def _onboard(
    *,
    key: str = "idem-1",
    payload: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
):
    request_headers = {
        "X-Service-Token": SERVICE_TOKEN,
        "Idempotency-Key": key,
    }
    if headers is not None:
        request_headers = {**request_headers, **headers}
    return client.post(
        ONBOARDING_URL,
        json=payload if payload is not None else _payload(),
        headers=request_headers,
    )


def _audit_events(tenant_id: uuid.UUID) -> list[AuditLog]:
    from linx_shared.db.base import engine

    with Session(engine) as session:
        return list(
            session.scalars(
                select(AuditLog)
                .where(AuditLog.tenant_id == tenant_id)
                .order_by(AuditLog.id)
            ).all()
        )


def test_auth_idempotency_header_and_tenant_payload_required(
    db_session, chirpstack
):
    anonymous = client.post(ONBOARDING_URL, json=_payload())
    assert anonymous.status_code == 401

    missing_key = client.post(
        ONBOARDING_URL,
        json=_payload(),
        headers={"X-Service-Token": SERVICE_TOKEN},
    )
    assert missing_key.status_code == 400
    assert "Idempotency-Key" in missing_key.json()["detail"]

    missing_tenant = _onboard(
        key="missing-tenant",
        payload=_payload(tenant=None),
    )
    assert missing_tenant.status_code == 422

    both = _onboard(
        key="both-tenants",
        payload=_payload(
            tenant={"name": "Ambos", "description": ""},
            tenant_id=str(uuid.uuid4()),
        ),
    )
    assert both.status_code == 422

    assert db_session.scalar(select(Application)) is None
    assert chirpstack.tenants == []
    assert chirpstack.applications == []


def test_create_infra_tenant_application_with_owner_jwt_and_secrets_once(
    db_session, jwt_private_key, chirpstack
):
    owner = _user(db_session)
    headers = {
        **_jwt_headers(jwt_private_key, sub=owner.id, permissions=[]),
    }
    payload = _payload(
        plan="standard",
        tenant={"name": "Fazenda Infra", "description": "headless"},
        credential={
            "name": "Integração Infra",
            "scopes": ["apps:read", "telemetry:read", "webhooks:write"],
        },
        network_connection={
            "name": "Rede própria",
            "provider_type": "generic_ingest",
            "config": {},
            "is_default": True,
        },
    )
    response = _onboard(key="owner-key-1", payload=payload, headers=headers)
    assert response.status_code == 201, response.text
    body = response.json()

    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["Idempotency-Key"] == "owner-key-1"
    assert body["tenant_id"]
    assert body["tenant"]["name"] == "Fazenda Infra"
    assert body["modality"] == "infra"
    assert body["plan"] == "standard"
    assert body["application"]["name"] == "Fábrica Infra"
    assert body["job_id"]
    assert body["job_status"] == "pending"
    assert body["endpoints"]["api_base_url"] == "/api/v1/ext/v1"
    assert body["endpoints"]["stream_url"].endswith("/stream")
    assert body["endpoints"]["ingest_url"]

    cred = body["credential"]
    assert cred["id"] == body["credentials"][0]["id"]
    assert cred["api_key"].startswith("linx_live_")
    connection = body["network_connection"]
    assert connection["ingest_token"].startswith("linx_ingest_")

    # Banco guarda só prefixo/hash, nunca segredo em claro.
    db_session.expire_all()
    tenant_id = uuid.UUID(body["tenant_id"])
    app_id = uuid.UUID(body["application"]["id"])
    row = db_session.get(ApiCredential, uuid.UUID(cred["id"]))
    assert row is not None
    assert row.key_prefix != cred["api_key"]
    assert row.key_prefix == cred["api_key"][: len(row.key_prefix)]
    conn_row = db_session.get(NetworkConnection, uuid.UUID(connection["id"]))
    assert conn_row is not None
    assert conn_row.ingest_token_hash != connection["ingest_token"].encode()

    tenant_row = db_session.get(Tenant, tenant_id)
    assert tenant_row is not None
    assert tenant_row.modality == "infra"
    assert tenant_row.plan == "standard"
    assert db_session.get(Application, app_id) is not None
    assert db_session.scalar(select(Job)) is not None
    membership = db_session.scalar(
        select(TenantUser).where(
            TenantUser.tenant_id == tenant_id,
            TenantUser.user_id == owner.id,
        )
    )
    assert membership is not None
    assert membership.is_admin is True
    assert len(chirpstack.tenants) == 1
    assert chirpstack.tenants[0]["id"] == str(tenant_id)
    assert len(chirpstack.applications) == 1

    # Replay: mesmo status/resultado sem nenhum segredo.
    replay = _onboard(key="owner-key-1", payload=payload, headers=headers)
    assert replay.status_code == 201, replay.text
    replay_body = replay.json()
    assert replay_body["tenant_id"] == body["tenant_id"]
    assert replay_body["application"]["id"] == body["application"]["id"]
    assert replay_body["job_id"] == body["job_id"]
    assert "api_key" not in replay_body["credential"]
    assert "ingest_token" not in replay_body["network_connection"]
    assert cred["api_key"] not in replay.text
    assert connection["ingest_token"] not in replay.text
    assert len(chirpstack.tenants) == 1
    assert len(chirpstack.applications) == 1

    # Corpo divergente com mesma chave -> conflito; nada novo é criado.
    divergent = _onboard(
        key="owner-key-1",
        payload={**payload, "application": {"name": "Outra App"}},
        headers=headers,
    )
    assert divergent.status_code == 409
    assert len(chirpstack.tenants) == 1
    assert len(chirpstack.applications) == 1


def test_service_token_tenant_creation_idempotency(db_session, chirpstack):
    payload = _payload(tenant={"name": "Tenant Idem", "description": ""})
    first = _onboard(key="create-1", payload=payload)
    replay = _onboard(key="create-1", payload=payload)
    assert first.status_code == 201, first.text
    assert replay.status_code == 201, replay.text
    assert replay.json()["tenant_id"] == first.json()["tenant_id"]
    assert replay.json()["application"]["id"] == (
        first.json()["application"]["id"]
    )
    assert len(chirpstack.tenants) == 1
    assert len(chirpstack.applications) == 1

    divergent = _onboard(
        key="create-1",
        payload={
            **payload,
            "tenant": {"name": "Outro Tenant", "description": ""},
        },
    )
    assert divergent.status_code == 409
    assert len(chirpstack.tenants) == 1

    second = _onboard(
        key="create-2",
        payload={
            **payload,
            "tenant": {"name": "Segundo Tenant", "description": ""},
        },
    )
    assert second.status_code == 201, second.text
    assert second.json()["tenant_id"] != first.json()["tenant_id"]
    assert len(chirpstack.tenants) == 2


def test_existing_tenant_id_auth_and_tenant_scoped_idempotency(
    db_session, jwt_private_key, chirpstack
):
    first_tenant = _tenant(db_session, plan="standard")
    second_tenant = _tenant(db_session, plan="standard")
    other = _tenant(db_session)

    owner_headers = _jwt_headers(jwt_private_key, first_tenant.id)
    non_owner = _onboard(
        key="denied-1",
        payload=_payload(tenant_id=str(first_tenant.id)),
        headers=_jwt_headers(jwt_private_key, other.id, permissions=[]),
    )
    assert non_owner.status_code == 403

    first = _onboard(
        key="shared-key",
        payload=_payload(tenant_id=str(first_tenant.id)),
        headers=owner_headers,
    )
    second = _onboard(
        key="shared-key",
        payload=_payload(tenant_id=str(second_tenant.id)),
    )
    assert first.status_code == 201, first.text
    assert second.status_code == 201, second.text
    assert first.json()["tenant_id"] == str(first_tenant.id)
    assert second.json()["tenant_id"] == str(second_tenant.id)
    assert (
        first.json()["application"]["id"] != second.json()["application"]["id"]
    )

    # Corpo divergente DENTRO do mesmo tenant -> 409.
    third = _onboard(
        key="shared-key",
        payload=_payload(
            tenant_id=str(first_tenant.id),
            application={"name": "Outra App"},
        ),
        headers=owner_headers,
    )
    assert third.status_code == 409
    assert len(chirpstack.tenants) == 0
    assert len(chirpstack.applications) == 2

    # Replay do tenant existente não repete segredos nem side effects.
    replay = _onboard(
        key="shared-key",
        payload=_payload(tenant_id=str(first_tenant.id)),
        headers=owner_headers,
    )
    assert replay.status_code == 201
    assert "api_key" not in replay.json()["credential"]
    assert len(chirpstack.applications) == 2


def test_audit_has_no_tokens_or_secrets(db_session):
    payload = _payload(
        network_connection={
            "name": "TTN",
            "provider_type": "generic_ingest",
            "config": {"api_key": "provider-secret-123"},
            "is_default": True,
        }
    )
    response = _onboard(key="audit-1", payload=payload)
    assert response.status_code == 201, response.text
    body = response.json()
    tenant_id = uuid.UUID(body["tenant_id"])
    api_key = body["credential"]["api_key"]
    ingest_token = body["network_connection"]["ingest_token"]

    events = [
        event
        for event in _audit_events(tenant_id)
        if event.action == "onboard"
    ]
    assert len(events) == 1
    event = events[0]
    serialized = json.dumps(event.delta)
    for secret in (api_key, ingest_token, "provider-secret-123"):
        assert secret not in serialized
    assert event.delta["modality"] == "infra"
    assert event.delta["plan"] == "free"
    assert event.delta["api_ids"] == [body["credential"]["id"]]
    assert event.delta["scopes"] == [
        ["apps:read", "telemetry:read", "webhooks:write"]
    ]


def test_plan_quotas_seeded_and_infra_does_not_zero_all_resources(
    db_session,
):
    response = _onboard(key="quota-1")
    assert response.status_code == 201, response.text
    tenant_id = uuid.UUID(response.json()["tenant_id"])

    rows = {
        row.resource: row.limit
        for row in db_session.scalars(
            select(TenantQuota).where(TenantQuota.tenant_id == tenant_id)
        ).all()
    }
    assert rows == quota_seed_for_plan("free")
    assert all(limit > 0 for limit in rows.values())
    assert rows["applications"] == 1
    assert "gateways" not in rows  # limite 0 não é semeado em massa

    second = client.post(
        f"/api/v1/tenant/{tenant_id}/applications",
        json={"name": "Segunda"},
        headers={"X-Service-Token": SERVICE_TOKEN},
    )
    assert second.status_code == 429
    assert second.json() == {
        "code": "quota_exceeded",
        "resource": "applications",
        "limit": 1,
        "current": 1,
    }


def test_infra_disables_saas_features_with_feature_disabled(
    db_session, jwt_private_key
):
    response = _onboard(key="feature-1")
    assert response.status_code == 201, response.text
    body = response.json()
    tenant_id = uuid.UUID(body["tenant_id"])
    app_id = body["application"]["id"]
    headers = _member_headers(db_session, tenant_id, jwt_private_key)

    # Regras: POST, GET (com e sem app), PATCH e DELETE bloqueados.
    class NoopSync:
        def claim_rule(self, rule_id, db):
            return False

    app.dependency_overrides[get_rule_sync_service] = lambda: NoopSync()
    try:
        rule_post = client.post(
            "/api/v1/rules",
            json={
                "application_id": app_id,
                "sensor_field": "temperature",
                "operator": ">",
                "threshold": 30,
                "action_type": "email",
            },
            headers=headers,
        )
    finally:
        app.dependency_overrides.pop(get_rule_sync_service, None)
    assert rule_post.status_code == 403
    assert rule_post.json() == {
        "code": "feature_disabled",
        "feature": "rules",
        "modality": "infra",
    }

    rule_row = Rule(
        tenant_id=tenant_id,
        application_id=uuid.UUID(app_id),
        sensor_field="temperature",
        operator=">",
        threshold=30,
        action_type="email",
    )
    db_session.add(rule_row)
    db_session.commit()

    list_without_app = client.get("/api/v1/rules", headers=headers)
    assert list_without_app.status_code == 403
    assert list_without_app.json() == {
        "code": "feature_disabled",
        "feature": "rules",
        "modality": "infra",
    }

    list_with_app = client.get(
        "/api/v1/rules",
        params={"application_id": app_id},
        headers=headers,
    )
    assert list_with_app.status_code == 403

    patch = client.patch(
        f"/api/v1/rules/{rule_row.id}",
        json={"threshold": 40},
        headers=headers,
    )
    assert patch.status_code == 403
    assert patch.json()["code"] == "feature_disabled"

    delete = client.delete(f"/api/v1/rules/{rule_row.id}", headers=headers)
    assert delete.status_code == 403
    assert delete.json()["code"] == "feature_disabled"
    db_session.expire_all()
    assert db_session.get(Rule, rule_row.id) is not None

    # Dashboard: histórico REST /api/v1/telemetry bloqueado em infra.
    dev_eui = "aabbccddeeff0011"
    db_session.add(
        Device(
            dev_eui=dev_eui,
            app_id=uuid.UUID(app_id),
            device_profile_id=uuid.uuid4(),
            join_eui="0011223344556677",
            app_key=b"encrypted",
        )
    )
    db_session.commit()
    dashboard = client.get(
        "/api/v1/telemetry",
        params={"dev_eui": dev_eui},
        headers=headers,
    )
    assert dashboard.status_code == 403
    assert dashboard.json() == {
        "code": "feature_disabled",
        "feature": "dashboard",
        "modality": "infra",
    }


def test_saas_regression_features_and_onboarding(db_session, jwt_private_key):
    tenant = _tenant(
        db_session, modality="saas", plan="standard", tags={"plan": "standard"}
    )
    response = _onboard(
        key="saas-1",
        payload=_payload(
            tenant_id=str(tenant.id),
            modality="saas",
            plan="standard",
        ),
        headers=_jwt_headers(jwt_private_key, tenant.id),
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["modality"] == "saas"
    assert body["plan"] == "standard"
    app_id = body["application"]["id"]

    class NoopSync:
        def claim_rule(self, rule_id, db):
            return False

    app.dependency_overrides[get_rule_sync_service] = lambda: NoopSync()
    try:
        rule = client.post(
            "/api/v1/rules",
            json={
                "application_id": app_id,
                "sensor_field": "temperature",
                "operator": ">",
                "threshold": 30,
                "action_type": "email",
            },
            headers=_jwt_headers(jwt_private_key, tenant.id),
        )
    finally:
        app.dependency_overrides.pop(get_rule_sync_service, None)
    assert rule.status_code == 201, rule.text


@pytest.mark.parametrize(
    "overrides",
    [
        {"modality": "other"},
        {"plan": "enterprise"},
        {"credential": {"name": "x", "scopes": ["not:allowed"]}},
    ],
)
def test_onboarding_rejects_invalid_whitelist_values(
    db_session, chirpstack, overrides
):
    before_tenants = db_session.scalar(
        select(func.count()).select_from(Tenant)
    )
    response = _onboard(key="invalid-1", payload=_payload(**overrides))
    assert response.status_code == 422
    assert len(chirpstack.tenants) == 0
    assert len(chirpstack.applications) == 0
    assert (
        db_session.scalar(select(func.count()).select_from(Application)) == 0
    )
    assert (
        db_session.scalar(select(func.count()).select_from(Tenant))
        == before_tenants
    )


def test_tenant_patch_merges_tags_and_plan_without_downgrade(
    db_session, jwt_private_key
):
    tenant = _tenant(
        db_session,
        plan="pro",
        tags={"plan": "pro", "env": "prod"},
    )
    headers = _jwt_headers(jwt_private_key, tenant.id)

    tags_only = client.patch(
        f"/api/v1/tenant/{tenant.id}",
        json={"tags": {"team": "infra"}},
        headers=headers,
    )
    assert tags_only.status_code == 200, tags_only.text
    body = tags_only.json()
    assert body["plan"] == "pro"
    assert body["tags"] == {
        "plan": "pro",
        "env": "prod",
        "team": "infra",
    }

    plan_and_tags = client.patch(
        f"/api/v1/tenant/{tenant.id}",
        json={"plan": "standard", "tags": {"env": "staging", "owner": "ops"}},
        headers=headers,
    )
    assert plan_and_tags.status_code == 200, plan_and_tags.text
    body = plan_and_tags.json()
    assert body["plan"] == "standard"
    assert body["tags"] == {
        "plan": "standard",
        "env": "staging",
        "team": "infra",
        "owner": "ops",
    }

    tags_plan = client.patch(
        f"/api/v1/tenant/{tenant.id}",
        json={"tags": {"plan": "pro", "owner": "sre"}},
        headers=headers,
    )
    assert tags_plan.status_code == 200, tags_plan.text
    body = tags_plan.json()
    assert body["plan"] == "pro"
    assert body["tags"]["plan"] == "pro"
    assert body["tags"]["owner"] == "sre"


def test_tenant_patch_validates_modality_and_plan_whitelist(
    db_session, jwt_private_key
):
    tenant = _tenant(db_session)
    headers = _jwt_headers(jwt_private_key, tenant.id)

    bad_modality = client.patch(
        f"/api/v1/tenant/{tenant.id}",
        json={"modality": "invalid"},
        headers=headers,
    )
    assert bad_modality.status_code == 422

    bad_plan = client.patch(
        f"/api/v1/tenant/{tenant.id}",
        json={"plan": "enterprise"},
        headers=headers,
    )
    assert bad_plan.status_code == 422

    ok = client.patch(
        f"/api/v1/tenant/{tenant.id}",
        json={"modality": "infra", "plan": "pro"},
        headers=headers,
    )
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["modality"] == "infra"
    assert body["plan"] == "pro"
    assert body["tags"]["plan"] == "pro"


def test_default_credential_uses_minimal_scopes(db_session):
    payload = _payload()
    payload.pop("credential")
    response = _onboard(key="default-scopes", payload=payload)
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["credential"]["scopes"] == ["apps:read", "telemetry:read"]
    assert body["credentials"][0]["api_key"].startswith("linx_live_")


def test_partial_failure_compensates_external_resources(
    db_session, rabbitmq, mqtt_admin, chirpstack, monkeypatch
):
    # Falha no put_user RabbitMQ compensa app + tenant criados.
    rabbitmq.error = ExternalServiceError("rabbitmq", "put_user", "boom")
    response = _onboard(
        key="fail-rabbit", payload=_payload(tenant={"name": "Fail Rabbit"})
    )
    assert response.status_code == 502
    assert len(chirpstack.deleted_applications) == 1
    assert len(chirpstack.deleted_tenants) == 1
    assert (
        db_session.scalar(select(Tenant).where(Tenant.name == "Fail Rabbit"))
        is None
    )
    assert db_session.scalar(select(Application)) is None

    # Falha parcial: put_user criou o utilizador e set_permissions falhou.
    rabbitmq.error = None
    original_set_permissions = rabbitmq.set_permissions

    def partial_rabbit_failure(user: str, regex: str) -> None:
        if user.startswith("tenant."):
            raise ExternalServiceError("rabbitmq", "set_permissions", "boom")
        original_set_permissions(user, regex)

    monkeypatch.setattr(rabbitmq, "set_permissions", partial_rabbit_failure)
    partial = _onboard(
        key="fail-rabbit-partial",
        payload=_payload(tenant={"name": "Fail Rabbit Partial"}),
    )
    assert partial.status_code == 502
    assert partial.json()["detail"].startswith(
        "Failed to provision RabbitMQ tenant"
    )
    assert len(chirpstack.deleted_applications) == 2
    assert len(chirpstack.deleted_tenants) == 2
    partial_app_id = chirpstack.deleted_applications[-1]
    assert rabbitmq.users == {}
    assert f"tenant.{partial_app_id}" in rabbitmq.deleted_users
    assert (
        db_session.scalar(
            select(Tenant).where(Tenant.name == "Fail Rabbit Partial")
        )
        is None
    )
    monkeypatch.undo()

    # Falha no MQTT compensa RabbitMQ + app + tenant.
    rabbitmq.error = None
    mqtt_admin.error = ExternalServiceError("mqtt", "provision", "boom")
    mqtt_fail = _onboard(
        key="fail-mqtt", payload=_payload(tenant={"name": "Fail MQTT"})
    )
    assert mqtt_fail.status_code == 502
    assert len(chirpstack.deleted_applications) == 3
    assert len(chirpstack.deleted_tenants) == 3
    assert len(rabbitmq.deleted_users) >= 2
    assert (
        db_session.scalar(select(Tenant).where(Tenant.name == "Fail MQTT"))
        is None
    )
    assert db_session.scalar(select(Application)) is None


def test_chirpstack_errors_return_502_and_compensate(db_session, chirpstack):
    chirpstack.tenant_error = ExternalServiceError(
        "chirpstack", "create_tenant", "down"
    )
    tenant_fail = _onboard(
        key="fail-cs-tenant",
        payload=_payload(tenant={"name": "Fail CS Tenant"}),
    )
    assert tenant_fail.status_code == 502
    assert tenant_fail.json()["detail"].startswith(
        "Failed to create tenant in ChirpStack"
    )
    assert len(chirpstack.tenants) == 0
    assert len(chirpstack.deleted_tenants) == 0
    assert (
        db_session.scalar(
            select(Tenant).where(Tenant.name == "Fail CS Tenant")
        )
        is None
    )

    chirpstack.tenant_error = None
    chirpstack.application_error = ExternalServiceError(
        "chirpstack", "create_application", "down"
    )
    app_fail = _onboard(
        key="fail-cs-app",
        payload=_payload(tenant={"name": "Fail CS App"}),
    )
    assert app_fail.status_code == 502
    assert app_fail.json()["detail"].startswith(
        "Failed to create application in ChirpStack"
    )
    assert len(chirpstack.deleted_tenants) == 1
    assert (
        db_session.scalar(select(Tenant).where(Tenant.name == "Fail CS App"))
        is None
    )
    assert db_session.scalar(select(Application)) is None


@contextmanager
def _integration_edge_client(monkeypatch) -> Iterator[TestClient]:
    """Monta integration-edge real com backends internos em ASGI.

    Apenas o ``telemetry_edge`` do tenant (serviço externo ao control_api) é
    substituído por um fake que valida os headers internos e devolve
    telemetria/SSE. Autenticação, cache Redis, validação no ``control_api`` e
    resolução da URL do tenant são reais.
    """
    repo_root = Path(__file__).resolve().parents[4]
    edge_src = (
        repo_root / "linx_core" / "services" / "integration_edge" / "src"
    )
    if str(edge_src) not in sys.path:
        sys.path.insert(0, str(edge_src))
    edge_main = importlib.import_module("integration_edge.main")
    edge_config = importlib.import_module("integration_edge.config")
    edge_settings = edge_config.settings

    monkeypatch.setattr(
        edge_settings, "control_api_url", "http://control-api.test"
    )
    monkeypatch.setattr(edge_settings, "telemetry_edge_url_fallback", "")
    monkeypatch.setattr(edge_settings, "audit_worker_enabled", False)

    telemetry_edge_backend = FastAPI()

    def _check_internal(app_id: str, request: Request) -> None:
        expected = derive_app_service_token(
            app_id, edge_settings.app_service_token_pepper
        )
        assert (
            request.headers.get("X-Edge-Service-Token") == expected
        ), "token derivado da app não chegou ao telemetry_edge"
        assert request.headers.get("X-Linx-App-Id") == app_id
        assert request.headers.get("X-Linx-Credential-Id")

    @telemetry_edge_backend.get("/internal/v1/apps/{app_id}/telemetry")
    async def fake_telemetry(app_id: str, request: Request) -> dict[str, Any]:
        _check_internal(app_id, request)
        return {
            "items": [
                {
                    "app_id": app_id,
                    "dev_eui": "0102030405060708",
                    "event_type": "up",
                    "timestamp": "2026-12-28T12:00:00+00:00",
                    "payload": {"temperature": 23.5},
                    "rssi": -80,
                    "snr": 7.0,
                }
            ],
            "next_cursor": None,
        }

    @telemetry_edge_backend.get("/internal/v1/apps/{app_id}/stream")
    async def fake_stream(app_id: str, request: Request) -> StreamingResponse:
        _check_internal(app_id, request)

        async def events() -> AsyncIterator[bytes]:
            yield (
                b'id: 1\nevent: up\ndata: {"app_id":"%s",'
                b'"dev_eui":"0102030405060708",'
                b'"payload":{"temperature":23.5}}\n\n' % app_id.encode()
            )

        return StreamingResponse(events(), media_type="text/event-stream")

    control_transport = httpx.ASGITransport(app=app)
    telemetry_transport = httpx.ASGITransport(app=telemetry_edge_backend)

    class RoutingTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(
            self, request: httpx.Request
        ) -> httpx.Response:
            if request.url.host == "control-api.test":
                return await control_transport.handle_async_request(request)
            if request.url.host.startswith("telemetry-edge-"):
                return await telemetry_transport.handle_async_request(request)
            raise httpx.ConnectError(
                f"unexpected host in test: {request.url.host}"
            )

    edge_app = edge_main.create_app()
    edge_app.state.http_client = httpx.AsyncClient(
        transport=RoutingTransport(), follow_redirects=False
    )
    try:
        with TestClient(edge_app) as edge_client:
            yield edge_client
    finally:
        edge_app.state.http_client = None


def test_revocation_blocks_external_api_webhook_telemetry_and_sse_e2e(
    db_session, jwt_private_key, monkeypatch, chirpstack
):
    """E2E Infra: onboarding -> API/telemetria/SSE/webhook -> revogação.

    ChirpStack/RabbitMQ/MQTT são fakes externos (conftest). O backend
    ``telemetry_edge`` do tenant é fake externo no helper acima; o
    ``control_api``, o cache Redis e o proxy ``integration_edge`` são reais.
    """
    chirpstack.profiles = [
        api.DeviceProfileListItem(id=PROFILE_ID, name="perfil")
    ]
    scopes = [
        "apps:read",
        "devices:read",
        "devices:write",
        "telemetry:read",
        "webhooks:read",
        "webhooks:write",
    ]
    response = _onboard(
        key="e2e-1",
        payload=_payload(
            tenant={"name": "E2E Infra", "description": ""},
            credential={"name": "E2E", "scopes": scopes},
        ),
    )
    assert response.status_code == 201, response.text
    body = response.json()
    tenant_id = body["tenant_id"]
    app_id = body["application"]["id"]
    credential_id = body["credential"]["id"]
    api_key = body["credential"]["api_key"]
    auth = {"Authorization": f"Bearer {api_key}"}
    owner_headers = _jwt_headers(jwt_private_key, uuid.UUID(tenant_id))

    # API externa (control_api) aceita a credencial criada.
    api_app = client.get(f"/api/v1/ext/v1/apps/{app_id}", headers=auth)
    assert api_app.status_code == 200, api_app.text
    assert api_app.json()["id"] == app_id
    assert (
        client.get(
            f"/api/v1/ext/v1/apps/{app_id}/devices", headers=auth
        ).status_code
        == 200
    )

    # Criação real de device pela API externa (ChirpStack fake).
    dev_eui = "0102030405060708"
    created_device = client.post(
        f"/api/v1/ext/v1/apps/{app_id}/devices",
        headers=auth,
        json={
            "dev_eui": dev_eui,
            "join_eui": "0011223344556677",
            "app_key": "00112233445566778899aabbccddeeff",
            "device_profile_id": PROFILE_ID,
        },
    )
    assert created_device.status_code == 201, created_device.text
    devices = client.get(f"/api/v1/ext/v1/apps/{app_id}/devices", headers=auth)
    assert devices.status_code == 200
    assert [item["dev_eui"] for item in devices.json()] == [dev_eui]

    # Webhook: control_api -> proxy interno para telemetry_edge (fake externo).
    edge_headers = {
        "X-Edge-Service-Token": derive_app_service_token(
            app_id, settings.app_service_token_pepper
        ),
        "X-Linx-Credential-Id": credential_id,
        "X-Linx-App-Id": app_id,
        "X-Linx-Request-Id": str(uuid.uuid4()),
        "X-Linx-Client-IP": "203.0.113.10",
    }
    webhook_calls: list[httpx.Request] = []

    def fake_webhook_backend(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/internal/v1/webhooks"
        assert (
            request.headers["X-Edge-Service-Token"]
            == edge_headers["X-Edge-Service-Token"]
        )
        assert request.headers["X-Linx-App-Id"] == app_id
        webhook_calls.append(request)
        if request.method == "POST":
            return httpx.Response(
                201,
                json={
                    "id": str(uuid.uuid4()),
                    "application_id": app_id,
                    "url": "https://example.com/hook",
                    "events": ["up"],
                    "enabled": True,
                    "secret": "whsec_once",
                    "created_at": datetime.now(timezone.utc).isoformat(),
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                },
            )
        return httpx.Response(200, json=[])

    monkeypatch.setattr(
        webhooks_routes,
        "_get_edge_client",
        lambda: httpx.Client(
            transport=httpx.MockTransport(fake_webhook_backend)
        ),
    )
    webhook = client.post(
        f"/internal/v1/apps/{app_id}/webhooks",
        json={"url": "https://example.com/hook", "events": ["up"]},
        headers=edge_headers,
    )
    assert webhook.status_code == 201, webhook.text
    assert webhook.json()["application_id"] == app_id
    assert len(webhook_calls) == 1

    # API externa via integration-edge real: telemetria + SSE + webhook.
    with _integration_edge_client(monkeypatch) as edge_client:
        telemetry = edge_client.get(
            f"/api/v1/ext/v1/apps/{app_id}/telemetry", headers=auth
        )
        assert telemetry.status_code == 200, telemetry.text
        assert telemetry.json()["items"][0]["payload"]["temperature"] == 23.5
        assert telemetry.json()["items"][0]["app_id"] == app_id

        stream = edge_client.get(
            f"/api/v1/ext/v1/apps/{app_id}/stream", headers=auth
        )
        assert stream.status_code == 200, stream.text
        assert stream.headers["content-type"].startswith("text/event-stream")
        assert b"event: up" in stream.content
        assert app_id.encode() in stream.content

        webhook_via_edge = edge_client.post(
            f"/api/v1/ext/v1/apps/{app_id}/webhooks",
            headers=auth,
            json={"url": "https://example.com/hook", "events": ["up"]},
        )
        assert webhook_via_edge.status_code == 201, webhook_via_edge.text
        assert webhook_via_edge.json()["application_id"] == app_id
        assert len(webhook_calls) == 2

        # Revoga a credencial via owner JWT e confirma bloqueio imediato.
        revoke_url = (
            f"/api/v1/tenant/{tenant_id}/applications/{app_id}"
            f"/api-keys/{credential_id}"
        )
        revoke = client.delete(revoke_url, headers=owner_headers)
        assert revoke.status_code == 204, revoke.text

        blocked = client.get(f"/api/v1/ext/v1/apps/{app_id}", headers=auth)
        assert blocked.status_code == 401
        blocked_devices = client.get(
            f"/api/v1/ext/v1/apps/{app_id}/devices", headers=auth
        )
        assert blocked_devices.status_code == 401

        # Webhook interno com headers stale: revalida no banco -> 401.
        stale_webhook = client.post(
            f"/internal/v1/apps/{app_id}/webhooks",
            json={"url": "https://example.com/hook", "events": ["up"]},
            headers=edge_headers,
        )
        assert stale_webhook.status_code == 401
        assert len(webhook_calls) == 2

        # integration_edge: cache invalidado + validação fail-closed.
        edge_app = edge_client.get(
            f"/api/v1/ext/v1/apps/{app_id}", headers=auth
        )
        assert edge_app.status_code == 401
        edge_telemetry = edge_client.get(
            f"/api/v1/ext/v1/apps/{app_id}/telemetry", headers=auth
        )
        assert edge_telemetry.status_code == 401
        edge_stream = edge_client.get(
            f"/api/v1/ext/v1/apps/{app_id}/stream", headers=auth
        )
        assert edge_stream.status_code == 401
        edge_webhook = edge_client.post(
            f"/api/v1/ext/v1/apps/{app_id}/webhooks",
            headers=auth,
            json={"url": "https://example.com/hook", "events": ["up"]},
        )
        assert edge_webhook.status_code == 401
        assert len(webhook_calls) == 2


def test_onboarding_network_connection_ingest_token_e2e(db_session):
    """Conexão southbound opcional: token uma vez e ingestão aceita."""
    response = _onboard(
        key="ingest-1",
        payload=_payload(
            network_connection={
                "name": "Ingestão",
                "provider_type": "generic_ingest",
                "config": {},
                "is_default": True,
            }
        ),
    )
    assert response.status_code == 201, response.text
    body = response.json()
    app_id = body["application"]["id"]
    connection_id = body["network_connection"]["id"]
    ingest_token = body["network_connection"]["ingest_token"]
    ingest_url = f"/api/v1/ingest/v1/generic_ingest/{connection_id}"

    class FakePublisher:
        def __init__(self) -> None:
            self.events: list[Any] = []

        def publish(self, event) -> None:
            self.events.append(event)

    publisher = FakePublisher()
    app.dependency_overrides[get_canonical_publisher] = lambda: publisher
    try:
        dev_eui = "0102030405060708"
        db_session.add(
            Device(
                dev_eui=dev_eui,
                app_id=uuid.UUID(app_id),
                device_profile_id=uuid.uuid4(),
                join_eui="0011223344556677",
                app_key=b"encrypted",
                network_connection_id=uuid.UUID(connection_id),
            )
        )
        db_session.commit()
        assert client.post(ingest_url, json={}).status_code == 401
        ingested = client.post(
            ingest_url,
            json={
                "dev_eui": dev_eui,
                "timestamp": "2026-12-28T12:00:00Z",
                "payload_raw": "AQIDBA==",
                "decoded": {"temperature": 23.5},
                "radio": {"rssi": -80, "snr": 7.0},
            },
            headers={"Authorization": f"Bearer {ingest_token}"},
        )
        assert ingested.status_code == 202, ingested.text
        assert ingested.json()["accepted"] is True
        assert len(publisher.events) == 1
        assert publisher.events[0].app_id == uuid.UUID(app_id)
        assert publisher.events[0].network_connection_id == uuid.UUID(
            connection_id
        )
    finally:
        app.dependency_overrides.pop(get_canonical_publisher, None)
