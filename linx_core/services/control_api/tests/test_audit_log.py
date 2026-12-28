"""Testes da trilha de auditoria do plano de controlo (#450)."""

from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import jwt
import pytest
from alembic import command
from alembic.config import Config
from chirpstack_api import api
from fastapi import HTTPException
from fastapi.testclient import TestClient
from linx_shared.auth import ACCESS_TOKEN_AUDIENCE, JWT_ISSUER
from linx_shared.auth_revocation import get_auth_metric, reset_auth_metrics
from linx_shared.core.exceptions import ExternalServiceError
from linx_shared.db.base import engine
from linx_shared.models.application import Application
from linx_shared.models.device import Device
from linx_shared.models.job import Job
from linx_shared.models.tenant import Tenant
from linx_shared.models.tenant_user import TenantUser
from linx_shared.models.user import User
from sqlalchemy import inspect, select, text
from sqlalchemy.orm import Session

from control_api.config import settings
from control_api.dependencies import (
    get_chirpstack_client,
    get_rule_sync_service,
)
from control_api.main import app
from control_api.models import AuditLog
from control_api.services import audit_service
from control_api.services.audit_service import (
    Actor,
    actor_from_credential,
    actor_from_edge,
    actor_from_principal,
    purge_expired_audit_logs,
    record_audit,
    sanitize_delta,
    system_actor,
)
from control_api.services.downlink_service import DownlinkService
from control_api.services.network_connection_service import (
    NetworkConnectionService,
    get_network_connection_service,
)
from tests.fakes import FakeChirpStackClient

SERVICE_TOKEN = "test-service-token-0123456789abcdef"
PROFILE_ID = "11111111-1111-4111-8111-111111111111"
DEV_EUI = "1122334455667788"

client = TestClient(app)


@pytest.fixture(autouse=True)
def _audit_own_session(monkeypatch) -> Generator[None, None, None]:
    """Usa conexão própria apontada ao Postgres de teste e limpa a tabela."""

    def factory() -> Session:
        return Session(bind=engine)

    monkeypatch.setattr(audit_service, "_session_factory", factory)
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM audit_log"))
    yield
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM audit_log"))


@pytest.fixture
def chirpstack():
    fake = FakeChirpStackClient()
    fake.profiles = [api.DeviceProfileListItem(id=PROFILE_ID, name="perfil")]

    def override() -> FakeChirpStackClient:
        return fake

    app.dependency_overrides[get_chirpstack_client] = override
    yield fake
    app.dependency_overrides.pop(get_chirpstack_client, None)


@pytest.fixture
def noop_network_service():
    class NoopAdapter:
        def validate_connection(self, connection) -> None:
            return None

    service = NetworkConnectionService(
        adapter_factory=lambda connection: NoopAdapter()
    )
    app.dependency_overrides[get_network_connection_service] = lambda: service
    yield service
    app.dependency_overrides.pop(get_network_connection_service, None)


@pytest.fixture
def noop_rule_sync():
    class NoopSync:
        def claim_rule(self, rule_id, db):
            return False

        def claim_deletion(self, deletion_id, db):
            return False

    app.dependency_overrides[get_rule_sync_service] = lambda: NoopSync()
    yield
    app.dependency_overrides.pop(get_rule_sync_service, None)


def _events(tenant_id: str | uuid.UUID | None = None) -> list[AuditLog]:
    with Session(engine) as session:
        query = select(AuditLog).order_by(AuditLog.id)
        if tenant_id is not None:
            query = query.where(
                AuditLog.tenant_id == uuid.UUID(str(tenant_id))
            )
        return list(session.scalars(query).all())


def _jwt(
    private_key: str,
    *,
    sub: uuid.UUID | None = None,
    tenant_id: str | uuid.UUID | None = None,
    permissions: list[str] | None = None,
    is_admin: bool = False,
) -> dict[str, str]:
    now = datetime.now(timezone.utc)
    resolved_permissions = list(permissions or [])
    if tenant_id is not None and not permissions:
        resolved_permissions = [f"tenant:{tenant_id}:admin"]
    token = jwt.encode(
        {
            "sub": str(sub or uuid4()),
            "type": "access",
            "is_admin": is_admin,
            "permissions": resolved_permissions,
            "iss": JWT_ISSUER,
            "aud": ACCESS_TOKEN_AUDIENCE,
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=10)).timestamp()),
        },
        private_key,
        algorithm="RS256",
    )
    return {"Authorization": f"Bearer {token}"}


def _tenant_app(db_session, name: str = "ACME"):
    tenant = Tenant(id=uuid4(), name=name, description="")
    application = Application(id=uuid4(), tenant_id=tenant.id, name="Fábrica")
    db_session.add_all([tenant, application])
    db_session.commit()
    return tenant, application


def _device_payload(app_id, **overrides):
    payload = {
        "dev_eui": DEV_EUI,
        "app_id": str(app_id),
        "join_eui": "0011223344556677",
        "app_key": "00112233445566778899aabbccddeeff",
        "device_profile_id": PROFILE_ID,
        "nickname": "Sensor 1",
    }
    payload.update(overrides)
    return payload


# --- unidade: sanitização, atores, best-effort -------------------------------


def test_sanitize_delta_denylist_recursiva_e_whitelist():
    delta = {
        "name": "  Sensor  ",
        "app_key": "abc",
        "client_secret": "x",
        "Set-Cookie": "sid=1",
        "x-service-token": "tok",
        "Authorization": "Bearer x",
        "nested": {
            "token": "drop",
            "password": "drop",
            "key": "drop",
            "label": " ok ",
            "items": [{"secret": "drop"}, {"safe": "v"}],
        },
        "ignored_by_whitelist": "x",
    }

    cleaned = sanitize_delta(
        delta, allowed_fields=["name", "nested", "app_key"]
    )

    assert cleaned == {
        "name": "Sensor",
        "nested": {"label": "ok", "items": [{"safe": "v"}]},
    }


def test_actor_canonico():
    uid = uuid4()
    assert actor_from_principal({"sub": str(uid)}) == Actor("user", str(uid))
    assert actor_from_principal(None) == Actor("service", "service-token")

    class Cred:
        id = uuid4()
        application_id = uuid4()

    assert actor_from_credential(Cred()) == Actor("service", str(Cred.id))
    assert actor_from_edge(Cred(), dev_eui=DEV_EUI) == Actor("edge", DEV_EUI)
    assert actor_from_edge(Cred(), app_id="app-1") == Actor("edge", "app-1")
    assert system_actor("tenant-teardown").type == "system"


def test_record_audit_falha_e_logada_critica_e_nao_propaga(caplog):
    def broken_factory():
        raise RuntimeError("db down")

    caplog.set_level(logging.CRITICAL, logger=audit_service.__name__)
    record_audit(
        tenant_id=uuid4(),
        actor=system_actor("test"),
        action="delete",
        resource_type="tenant",
        resource_id=uuid4(),
        session_factory=broken_factory,
    )

    assert any(
        "audit.write_failed" in record.getMessage()
        for record in caplog.records
    )


def test_record_audit_commit_falha_nao_propaga(monkeypatch, caplog):
    class BrokenSession:
        def add(self, obj):
            pass

        def commit(self):
            raise RuntimeError("commit failed")

        def rollback(self):
            pass

        def close(self):
            pass

    caplog.set_level(logging.CRITICAL, logger=audit_service.__name__)
    record_audit(
        tenant_id=uuid4(),
        actor=Actor("user", str(uuid4())),
        action="update",
        resource_type="tenant",
        resource_id=uuid4(),
        session_factory=BrokenSession,
    )
    assert any(
        "audit.write_failed" in record.getMessage()
        for record in caplog.records
    )


def test_metricas_auditoria_falha_e_ator_invalido():
    reset_auth_metrics()
    record_audit(
        tenant_id=uuid4(),
        actor=("bogus", "x"),
        action="update",
        resource_type="tenant",
        resource_id=uuid4(),
    )
    assert get_auth_metric("audit.invalid_actor") == 1
    assert get_auth_metric("audit.write_failed") == 0

    def broken_factory():
        raise RuntimeError("db down")

    record_audit(
        tenant_id=uuid4(),
        actor=system_actor("test"),
        action="delete",
        resource_type="tenant",
        resource_id=uuid4(),
        session_factory=broken_factory,
    )
    assert get_auth_metric("audit.write_failed") == 1
    reset_auth_metrics()


def test_downlink_502_falha_nao_gera_evento(db_session):
    tenant, application = _tenant_app(db_session)
    db_session.add(
        Device(
            id=uuid4(),
            dev_eui=DEV_EUI,
            app_id=application.id,
            device_profile_id=uuid4(),
            join_eui="0011223344556677",
            app_key=b"encrypted",
            nickname=None,
            sensor_type=None,
        )
    )
    db_session.commit()
    fake = FakeChirpStackClient()
    fake.enqueue_error = ExternalServiceError("chirpstack", "enqueue", "boom")

    with pytest.raises(HTTPException) as exc:
        DownlinkService(max_attempts=1).enqueue(
            db_session, fake, application.id, DEV_EUI, b"\x01", 1, False
        )

    assert exc.value.status_code == 502
    assert _events(tenant.id) == []


# --- matriz 2xx vs 4xx e atores ---------------------------------------------


def test_tenant_application_matrix_2xx_e_4xx(
    db_session, jwt_private_key, chirpstack
):
    user_id = uuid4()
    headers = _jwt(jwt_private_key, sub=user_id, is_admin=True)
    headers["X-Request-Id"] = "req-audit-tenant"

    create = client.post(
        "/api/v1/tenant/",
        headers=headers,
        json={"name": "Novo", "description": "desc"},
    )
    assert create.status_code == 201, create.text
    tenant_id = create.json()["id"]

    update = client.patch(
        f"/api/v1/tenant/{tenant_id}",
        headers=headers,
        json={"description": "nova"},
    )
    assert update.status_code == 200, update.text

    app_create = client.post(
        f"/api/v1/tenant/{tenant_id}/applications",
        headers=headers,
        json={"name": "App", "description": "d"},
    )
    assert app_create.status_code == 201, app_create.text
    app_id = app_create.json()["id"]

    app_update = client.patch(
        f"/api/v1/tenant/{tenant_id}/applications/{app_id}",
        headers=headers,
        json={"name": "App 2"},
    )
    assert app_update.status_code == 200, app_update.text

    provision = client.post(
        f"/api/v1/tenant/{tenant_id}/applications/{app_id}/provision",
        headers=headers,
    )
    assert provision.status_code == 202, provision.text

    job = db_session.query(Job).filter(Job.subject_id == app_id).one()
    job.status = "succeeded"
    db_session.commit()

    # falha 4xx não gera evento
    before = len(_events(tenant_id))
    missing = client.post(
        f"/api/v1/tenant/{uuid4()}/applications",
        headers=headers,
        json={"name": "App", "description": "d"},
    )
    assert missing.status_code in (403, 404)
    assert len(_events(tenant_id)) == before

    delete = client.delete(
        f"/api/v1/tenant/{tenant_id}/applications/{app_id}",
        headers=headers,
    )
    assert delete.status_code == 204, delete.text

    events = _events(tenant_id)
    assert [
        (e.action, e.resource_type, e.actor_type, e.actor_id) for e in events
    ] == [
        ("create", "tenant", "user", str(user_id)),
        ("update", "tenant", "user", str(user_id)),
        ("create", "application", "user", str(user_id)),
        ("update", "application", "user", str(user_id)),
        ("provision", "application", "user", str(user_id)),
        ("delete", "application", "user", str(user_id)),
    ]
    assert events[0].request_id == "req-audit-tenant"
    assert events[0].resource_id == tenant_id
    assert events[1].delta == {"description": "nova"}


def test_device_rule_contact_credentials_network_matrix(
    db_session,
    jwt_private_key,
    chirpstack,
    noop_rule_sync,
    noop_network_service,
):
    tenant, application = _tenant_app(db_session)
    user_id = uuid4()
    db_session.add(
        User(
            id=user_id,
            email=f"user-{user_id}@example.com",
            password_hash="x",
        )
    )
    db_session.add(
        TenantUser(tenant_id=tenant.id, user_id=user_id, is_admin=True)
    )
    db_session.commit()
    headers = _jwt(jwt_private_key, sub=user_id, tenant_id=tenant.id)

    device = client.post(
        "/api/v1/devices",
        headers=headers,
        json=_device_payload(application.id),
    )
    assert device.status_code == 201, device.text
    device_id = device.json()["id"]

    device_update = client.patch(
        f"/api/v1/devices/{device_id}",
        headers=headers,
        json={"nickname": "Novo nome"},
    )
    assert device_update.status_code == 200, device_update.text

    rule = client.post(
        "/api/v1/rules",
        headers=headers,
        json={
            "application_id": str(application.id),
            "sensor_field": "temperatura",
            "operator": ">",
            "threshold": 40.0,
            "action_type": "downlink",
        },
    )
    assert rule.status_code == 201, rule.text
    rule_id = rule.json()["id"]

    contact = client.post(
        f"/api/v1/applications/{application.id}/notification-contacts",
        headers=headers,
        json={"channel": "email", "label": "Ops", "value": "a@b.co"},
    )
    assert contact.status_code == 201, contact.text
    contact_id = contact.json()["id"]

    credential = client.post(
        f"/api/v1/tenant/{tenant.id}/applications/{application.id}/api-keys",
        headers=headers,
        json={"name": "Integração", "scopes": ["devices:read"]},
    )
    assert credential.status_code == 201, credential.text
    credential_id = credential.json()["id"]

    rotate = client.post(
        f"/api/v1/tenant/{tenant.id}/applications/{application.id}/"
        f"api-keys/{credential_id}/rotate",
        headers=headers,
    )
    assert rotate.status_code == 200, rotate.text

    network = client.post(
        f"/api/v1/tenant/{tenant.id}/applications/{application.id}/"
        "network-connections",
        headers=headers,
        json={
            "name": "TTN",
            "provider_type": "ttn",
            "is_default": True,
            "config": {
                "base_url": "https://eu1.cloud.thethings.network",
                "api_key": "NNSXS.super-secret",
                "application_id": "app",
            },
        },
    )
    assert network.status_code == 201, network.text
    connection_id = network.json()["id"]

    # 4xx: device duplicado e credencial sem permissão
    before = len(_events(tenant.id))
    dup = client.post(
        "/api/v1/devices",
        headers=headers,
        json=_device_payload(application.id),
    )
    assert dup.status_code == 409
    assert len(_events(tenant.id)) == before

    device_delete = client.delete(
        f"/api/v1/devices/{device_id}", headers=headers
    )
    assert device_delete.status_code == 204, device_delete.text

    rule_delete = client.delete(f"/api/v1/rules/{rule_id}", headers=headers)
    assert rule_delete.status_code == 204, rule_delete.text

    contact_update = client.patch(
        f"/api/v1/applications/{application.id}/notification-contacts/"
        f"{contact_id}",
        headers=headers,
        json={"label": "Ops 2"},
    )
    assert contact_update.status_code == 200, contact_update.text

    credential_revoke = client.delete(
        f"/api/v1/tenant/{tenant.id}/applications/{application.id}/"
        f"api-keys/{credential_id}",
        headers=headers,
    )
    assert credential_revoke.status_code == 204, credential_revoke.text

    rotate_token = client.post(
        f"/api/v1/tenant/{tenant.id}/applications/{application.id}/"
        f"network-connections/{connection_id}/rotate-ingest-token",
        headers=headers,
    )
    assert rotate_token.status_code == 200, rotate_token.text

    network_delete = client.delete(
        f"/api/v1/tenant/{tenant.id}/applications/{application.id}/"
        f"network-connections/{connection_id}",
        headers=headers,
    )
    assert network_delete.status_code == 204, network_delete.text

    events = _events(tenant.id)
    triples = [
        (e.action, e.resource_type, e.actor_type, e.actor_id) for e in events
    ]
    assert triples == [
        ("create", "device", "user", str(user_id)),
        ("update", "device", "user", str(user_id)),
        ("create", "rule", "user", str(user_id)),
        ("create", "notification_contact", "user", str(user_id)),
        ("create", "api_credential", "user", str(user_id)),
        ("rotate", "api_credential", "user", str(user_id)),
        ("create", "network_connection", "user", str(user_id)),
        ("delete", "device", "user", str(user_id)),
        ("delete", "rule", "user", str(user_id)),
        ("update", "notification_contact", "user", str(user_id)),
        ("revoke", "api_credential", "user", str(user_id)),
        ("rotate", "network_connection", "user", str(user_id)),
        ("delete", "network_connection", "user", str(user_id)),
    ]
    serialized = json.dumps([e.delta for e in events])
    assert "super-secret" not in serialized
    assert "NNSXS" not in serialized
    assert "devices:read" in serialized  # scope permitido no delta


def test_board_membership_webhooks_jwt_and_internal_device_actor(
    db_session,
    jwt_private_key,
    noop_rule_sync,
    external_context,
):
    external_context.chirpstack.profiles = [
        api.DeviceProfileListItem(id=PROFILE_ID, name="perfil")
    ]
    tenant, application = _tenant_app(db_session)
    admin_id = uuid4()
    headers = _jwt(jwt_private_key, sub=admin_id, tenant_id=tenant.id)
    member_id = uuid4()
    user = User(
        id=member_id,
        email=f"member-{member_id}@example.com",
        password_hash="x",
    )
    db_session.add(user)
    db_session.commit()

    member = client.post(
        f"/api/v1/tenant/{tenant.id}/members",
        headers=headers,
        json={"user_id": str(member_id), "is_admin": False},
    )
    assert member.status_code == 201, member.text

    board = client.post(
        f"/api/v1/tenant/{tenant.id}/applications/{application.id}/"
        "board-integrations",
        headers=headers,
        json={"kind": "thingsboard"},
    )
    assert board.status_code == 201, board.text
    board_id = board.json()["id"]

    board_update = client.patch(
        f"/api/v1/tenant/{tenant.id}/applications/{application.id}/"
        f"board-integrations/{board_id}",
        headers=headers,
        json={"enabled": False},
    )
    assert board_update.status_code == 200, board_update.text

    board_rotate = client.post(
        f"/api/v1/tenant/{tenant.id}/applications/{application.id}/"
        f"board-integrations/{board_id}/rotate-token",
        headers=headers,
    )
    assert board_rotate.status_code == 200, board_rotate.text

    board_delete = client.delete(
        f"/api/v1/tenant/{tenant.id}/applications/{application.id}/"
        f"board-integrations/{board_id}",
        headers=headers,
    )
    assert board_delete.status_code == 204, board_delete.text

    member_delete = client.delete(
        f"/api/v1/tenant/{tenant.id}/members/{member_id}",
        headers=headers,
    )
    assert member_delete.status_code == 204, member_delete.text

    # Rota interna (edge) de device: ator edge com dev_eui.
    ctx = external_context
    ctx.db.add(
        __import__(
            "linx_shared.models.application_instance",
            fromlist=["ApplicationInstance"],
        ).ApplicationInstance(
            app_id=ctx.application.id,
            telemetry_edge_url="http://edge:8000",
        )
    )
    ctx.db.commit()
    credential = ctx.credential(["devices:write"])
    internal_create = client.post(
        f"/internal/v1/apps/{ctx.application.id}/devices",
        headers=ctx.headers(credential),
        json=_device_payload(ctx.application.id),
    )
    assert internal_create.status_code == 201, internal_create.text

    internal_delete = client.delete(
        f"/internal/v1/apps/{ctx.application.id}/devices/{DEV_EUI}",
        headers=ctx.headers(credential),
    )
    assert internal_delete.status_code == 204, internal_delete.text

    events = _events(tenant.id)
    assert [
        (e.action, e.resource_type, e.actor_type, e.actor_id) for e in events
    ] == [
        ("upsert", "tenant_member", "user", str(admin_id)),
        ("create", "board_integration", "user", str(admin_id)),
        ("update", "board_integration", "user", str(admin_id)),
        ("rotate", "board_integration", "user", str(admin_id)),
        ("delete", "board_integration", "user", str(admin_id)),
        ("delete", "tenant_member", "user", str(admin_id)),
    ]
    edge_events = _events(ctx.tenant.id)
    assert [
        (e.action, e.resource_type, e.actor_type, e.actor_id)
        for e in edge_events
    ] == [
        ("create", "device", "edge", DEV_EUI),
        ("delete", "device", "edge", DEV_EUI),
    ]


def test_tenant_teardown_audit_system_actor(
    db_session, jwt_private_key, chirpstack
):
    tenant, _application = _tenant_app(db_session)
    headers = _jwt(jwt_private_key, tenant_id=tenant.id)
    response = client.delete(f"/api/v1/tenant/{tenant.id}", headers=headers)
    assert response.status_code == 204, response.text
    events = _events(tenant.id)
    assert len(events) == 1
    event = events[0]
    assert (event.action, event.resource_type) == ("delete", "tenant")
    assert event.actor_type == "system"
    assert event.actor_id == "tenant-teardown"


def test_audit_failure_does_not_revert_mutation(
    db_session, jwt_private_key, monkeypatch, caplog
):
    tenant, _ = _tenant_app(db_session, "Original")
    headers = _jwt(jwt_private_key, tenant_id=tenant.id)
    monkeypatch.setattr(
        audit_service,
        "_session_factory",
        lambda: (_ for _ in ()).throw(RuntimeError("audit down")),
    )
    caplog.set_level(logging.CRITICAL)

    response = client.patch(
        f"/api/v1/tenant/{tenant.id}",
        headers=headers,
        json={"name": "Alterado"},
    )

    assert response.status_code == 200, response.text
    assert response.json()["name"] == "Alterado"
    db_session.expire_all()
    assert db_session.get(Tenant, tenant.id).name == "Alterado"
    assert _events(tenant.id) == []
    assert any("audit.write_failed" in r.getMessage() for r in caplog.records)


def test_external_api_device_e_downlink_service_actor(external_context):
    ctx = external_context
    ctx.chirpstack.profiles = [
        api.DeviceProfileListItem(id=PROFILE_ID, name="perfil")
    ]
    credential, full_key = ctx.service.create(
        ctx.db,
        application_id=ctx.application.id,
        name="Externa",
        scopes=["devices:write", "devices:read", "downlinks:write"],
        expires_at=None,
        created_by=None,
    )
    headers = {"Authorization": f"Bearer {full_key}"}
    base = f"/api/v1/ext/v1/apps/{ctx.application.id}"

    created = client.post(
        f"{base}/devices",
        headers=headers,
        json=_device_payload(ctx.application.id),
    )
    assert created.status_code == 201, created.text

    downlink = client.post(
        f"{base}/devices/{DEV_EUI}/downlinks",
        headers=headers,
        json={"data": "AQ==", "f_port": 1, "confirmed": False},
    )
    assert downlink.status_code == 202, downlink.text

    listener = client.delete(
        f"{base}/devices/{DEV_EUI}",
        headers=headers,
    )
    assert listener.status_code == 204, listener.text

    events = _events(ctx.tenant.id)
    assert [
        (e.action, e.resource_type, e.actor_type, e.actor_id) for e in events
    ] == [
        ("create", "device", "service", str(credential.id)),
        ("create", "downlink", "service", str(credential.id)),
        ("delete", "device", "service", str(credential.id)),
    ]
    assert "app_key" not in events[0].delta
    assert "data" not in events[1].delta


# --- leitura, RBAC, paginação, exportação -----------------------------------


def _insert_events(
    *, tenant_id: uuid.UUID, count: int = 3, base: datetime | None = None
) -> list[int]:
    base = base or datetime.now(timezone.utc) - timedelta(hours=1)
    ids: list[int] = []
    with Session(engine) as session:
        shared = base
        for index in range(count):
            row = AuditLog(
                tenant_id=tenant_id,
                actor_type="user",
                actor_id=str(uuid4()),
                action="create",
                resource_type="device",
                resource_id=f"dev-{index}",
                request_id=f"req-{index}",
                delta={"index": index, "nested": {"ok": True}},
                created_at=shared,
            )
            session.add(row)
            session.flush()
            ids.append(row.id)
        session.commit()
    return ids


def test_list_rbac_isolamento_e_paginacao_estavel(db_session, jwt_private_key):
    tenant_a = Tenant(id=uuid4(), name="A", description="")
    tenant_b = Tenant(id=uuid4(), name="B", description="")
    db_session.add_all([tenant_a, tenant_b])
    db_session.commit()
    ids = _insert_events(tenant_id=tenant_a.id, count=3)
    _insert_events(tenant_id=tenant_b.id, count=2)

    tenant_admin = _jwt(jwt_private_key, tenant_id=tenant_a.id)
    assert (
        client.get(
            f"/api/v1/tenant/{tenant_a.id}/audit",
            headers=_jwt(jwt_private_key, tenant_id=tenant_b.id),
        ).status_code
        == 403
    )
    assert (
        client.get(
            f"/api/v1/tenant/{tenant_a.id}/audit",
            headers=_jwt(
                jwt_private_key,
                permissions=[f"tenant:{tenant_a.id}:read"],
            ),
        ).status_code
        == 403
    )

    first = client.get(
        f"/api/v1/tenant/{tenant_a.id}/audit?limit=2",
        headers=tenant_admin,
    )
    assert first.status_code == 200, first.text
    body = first.json()
    assert [item["id"] for item in body["items"]] == [ids[2], ids[1]]
    assert body["next_cursor"] is not None

    second = client.get(
        f"/api/v1/tenant/{tenant_a.id}/audit",
        params={"limit": 2, "cursor": body["next_cursor"]},
        headers=tenant_admin,
    )
    assert second.status_code == 200, second.text
    assert [item["id"] for item in second.json()["items"]] == [ids[0]]
    assert second.json()["next_cursor"] is None

    invalid_cursor = client.get(
        f"/api/v1/tenant/{tenant_a.id}/audit?cursor=bad",
        headers=tenant_admin,
    )
    assert invalid_cursor.status_code == 422

    # RBAC admin global vs não-admin
    admin = _jwt(jwt_private_key, is_admin=True)
    assert (
        client.get("/api/v1/admin/audit", headers=tenant_admin).status_code
        == 403
    )
    admin_list = client.get(
        f"/api/v1/admin/audit?tenant_id={tenant_a.id}",
        headers=admin,
    )
    assert admin_list.status_code == 200
    assert len(admin_list.json()["items"]) == 3


def test_export_streaming_jsonl_csv_audita_export_e_valida_filtros(
    db_session, jwt_private_key
):
    tenant, _ = _tenant_app(db_session)
    _insert_events(tenant_id=tenant.id, count=3)
    headers = _jwt(jwt_private_key, tenant_id=tenant.id)
    since = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    until = (datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat()

    missing = client.get(
        f"/api/v1/tenant/{tenant.id}/audit/export",
        headers=headers,
    )
    assert missing.status_code == 422

    too_wide = client.get(
        f"/api/v1/tenant/{tenant.id}/audit/export",
        params={
            "since": (
                datetime.now(timezone.utc) - timedelta(days=367)
            ).isoformat(),
            "until": until,
            "limit": 10,
        },
        headers=headers,
    )
    assert too_wide.status_code == 422

    exported = client.get(
        f"/api/v1/tenant/{tenant.id}/audit/export",
        params={
            "since": since,
            "until": until,
            "limit": 2,
            "format": "jsonl",
        },
        headers={**headers, "X-Request-Id": "req-export-jsonl"},
    )
    assert exported.status_code == 200, exported.text
    assert exported.headers["content-type"].startswith("application/x-ndjson")
    assert (
        'attachment; filename="audit-'
        in exported.headers["content-disposition"]
    )
    lines = [line for line in exported.text.splitlines() if line]
    assert len(lines) == 2
    assert json.loads(lines[0])["delta"]["nested"] == {"ok": True}

    csv_resp = client.get(
        f"/api/v1/tenant/{tenant.id}/audit/export",
        params={
            "since": since,
            "until": until,
            "limit": 10,
            "format": "csv",
        },
        headers=headers,
    )
    assert csv_resp.status_code == 200, csv_resp.text
    assert csv_resp.headers["content-type"].startswith("text/csv")
    csv_lines = csv_resp.text.splitlines()
    assert csv_lines[0].startswith("id,tenant_id,actor_type")
    assert len(csv_lines) >= 4

    export_events = [
        event for event in _events(tenant.id) if event.action == "export"
    ]
    assert len(export_events) == 2
    assert all(
        event.resource_type == "audit_log" and event.actor_type == "user"
        for event in export_events
    )
    assert export_events[0].delta["format"] == "jsonl"
    assert export_events[0].delta["rows"] == 2
    assert export_events[0].request_id == "req-export-jsonl"
    assert export_events[1].delta["format"] == "csv"
    assert export_events[1].delta["rows"] == 4


def test_admin_export_rbac_e_tenant_filter(db_session, jwt_private_key):
    tenant_a, _ = _tenant_app(db_session, "A")
    tenant_b, _ = _tenant_app(db_session, "B")
    _insert_events(tenant_id=tenant_a.id, count=2)
    _insert_events(tenant_id=tenant_b.id, count=1)
    since = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    until = (datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat()

    forbidden = client.get(
        "/api/v1/admin/audit/export",
        params={"since": since, "until": until, "limit": 10},
        headers=_jwt(jwt_private_key, tenant_id=tenant_a.id),
    )
    assert forbidden.status_code == 403

    exported = client.get(
        "/api/v1/admin/audit/export",
        params={
            "since": since,
            "until": until,
            "limit": 10,
            "tenant_id": str(tenant_a.id),
        },
        headers={
            **_jwt(jwt_private_key, is_admin=True),
            "X-Request-Id": "req-export-admin",
        },
    )
    assert exported.status_code == 200, exported.text
    assert len([line for line in exported.text.splitlines() if line]) == 2
    export_events = [e for e in _events(tenant_a.id) if e.action == "export"]
    assert len(export_events) == 1
    assert export_events[0].delta["filters"]["tenant_id"] == str(tenant_a.id)
    assert export_events[0].request_id == "req-export-admin"


# --- retenção/purge e migração ----------------------------------------------


def test_purge_em_lotes_com_advisory_lock():
    tenant_id = uuid4()
    now = datetime.now(timezone.utc)
    old = now - timedelta(days=400)
    with Session(engine) as session:
        for index in range(2):
            session.add(
                AuditLog(
                    tenant_id=tenant_id,
                    actor_type="system",
                    actor_id="test",
                    action="create",
                    resource_type="device",
                    resource_id=f"old-{index}",
                    delta={},
                    created_at=old,
                )
            )
        session.add(
            AuditLog(
                tenant_id=tenant_id,
                actor_type="system",
                actor_id="test",
                action="create",
                resource_type="device",
                resource_id="fresh",
                delta={},
                created_at=now,
            )
        )
        session.commit()

    # Segura o advisory lock numa transação e confirma que o purge espera.
    lock_conn = engine.connect()
    lock_tx = lock_conn.begin()
    lock_conn.execute(
        text(
            "SELECT pg_advisory_xact_lock("
            "hashtextextended('audit_log_purge', 0))"
        )
    )
    result: dict[str, int] = {}

    def run_purge() -> None:
        result["removed"] = purge_expired_audit_logs(
            retention_days=365,
            batch_size=1,
            session_factory=lambda: Session(bind=engine),
        )

    worker = threading.Thread(target=run_purge)
    worker.start()
    time.sleep(0.3)
    assert worker.is_alive()
    lock_tx.commit()
    lock_conn.close()
    worker.join(timeout=5)
    assert not worker.is_alive()
    assert result["removed"] == 2
    assert len(_events(tenant_id)) == 1
    assert _events(tenant_id)[0].resource_id == "fresh"

    hard_deleted = purge_expired_audit_logs(
        retention_days=365,
        batch_size=10,
        session_factory=lambda: Session(bind=engine),
    )
    assert hard_deleted == 0


def test_migration_0008_upgrade_downgrade(monkeypatch):
    import logging.config

    # env.py chama fileConfig(); não queremos que desligue loggers do pytest.
    monkeypatch.setattr(logging.config, "fileConfig", lambda *a, **k: None)
    alembic_ini = Path(__file__).resolve().parents[1] / "alembic.ini"
    config = Config(str(alembic_ini))
    # A env.py usa settings.database_url; garante que aponta ao teste.
    assert settings.database_url.startswith("postgresql")

    try:
        with engine.begin() as conn:
            conn.execute(text("DROP TABLE IF EXISTS audit_log"))
            conn.execute(
                text(
                    "CREATE TABLE IF NOT EXISTS "
                    "alembic_version_control_api ("
                    "version_num VARCHAR(32) NOT NULL PRIMARY KEY)"
                )
            )
            conn.execute(text("DELETE FROM alembic_version_control_api"))
            conn.execute(
                text(
                    "INSERT INTO alembic_version_control_api "
                    "(version_num) VALUES ('a7b8c9d0e1f2')"
                )
            )
        command.upgrade(config, "head")
        assert inspect(engine).has_table("audit_log")
        columns = {
            col["name"] for col in inspect(engine).get_columns("audit_log")
        }
        assert {
            "id",
            "tenant_id",
            "actor_type",
            "actor_id",
            "action",
            "resource_type",
            "resource_id",
            "request_id",
            "delta",
            "created_at",
        } <= columns

        command.downgrade(config, "a7b8c9d0e1f2")
        assert not inspect(engine).has_table("audit_log")
    finally:
        command.upgrade(config, "head")
        assert inspect(engine).has_table("audit_log")


def test_openapi_documents_audit_routes():
    spec = client.get("/openapi.json").json()
    for path in (
        "/api/v1/tenant/{tenant_id}/audit",
        "/api/v1/tenant/{tenant_id}/audit/export",
        "/api/v1/admin/audit",
        "/api/v1/admin/audit/export",
    ):
        assert path in spec["paths"]
