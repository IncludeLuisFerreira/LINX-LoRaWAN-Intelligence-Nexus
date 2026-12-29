"""Testes da frota de gateways compartilhados (#459)."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from chirpstack_api import api
from fastapi.testclient import TestClient
from linx_shared.auth import ACCESS_TOKEN_AUDIENCE, JWT_ISSUER
from linx_shared.auth_revocation import tenant_version_key
from linx_shared.db.base import engine
from linx_shared.models.tenant import Tenant
from linx_shared.models.tenant_user import TenantUser
from linx_shared.models.user import User
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from control_api.config import (
    parse_gateway_ops_tenant_allowlist,
    settings,
)
from control_api.dependencies import get_chirpstack_client
from control_api.main import app
from control_api.models import AuditLog, GatewayInventory
from control_api.redis_client import get_auth_redis
from control_api.services import audit_service
from control_api.services.gateway_fleet import (
    alert_for_status,
    classify_gateway_status,
)
from tests.fakes import FakeChirpStackClient

SERVICE_TOKEN = "test-service-token-0123456789abcdef"
BASE = "/api/v1/ops/gateways"
GW_ONLINE = "0123456789abcdef"
GW_DEGRADED = "fedcba9876543210"
GW_OFFLINE = "0011223344556677"
GW_NEVER = "aabbccddeeff0011"
client = TestClient(app)


@pytest.fixture(autouse=True)
def chirpstack():
    fake = FakeChirpStackClient()
    app.dependency_overrides[get_chirpstack_client] = lambda: fake
    yield fake
    app.dependency_overrides.pop(get_chirpstack_client, None)


@pytest.fixture(autouse=True)
def _audit_own_session(monkeypatch):
    monkeypatch.setattr(
        audit_service,
        "_session_factory",
        lambda: Session(bind=engine),
    )
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM audit_log"))
        conn.execute(text("DELETE FROM gateway_inventory"))
    yield
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM audit_log"))
        conn.execute(text("DELETE FROM gateway_inventory"))


def _tenant(db: Session, name: str = "Ops Tenant") -> Tenant:
    tenant = Tenant(id=uuid.uuid4(), name=f"{name}-{uuid.uuid4().hex[:6]}")
    db.add(tenant)
    db.commit()
    return tenant


def _user(db: Session, *, is_admin: bool = False) -> User:
    user = User(
        id=uuid.uuid4(),
        email=f"user-{uuid.uuid4().hex[:8]}@example.com",
        password_hash="x",
        is_admin=is_admin,
    )
    db.add(user)
    db.commit()
    return user


def _membership(
    db: Session,
    tenant: Tenant,
    user: User,
    *,
    gateway_admin: bool,
) -> TenantUser:
    membership = TenantUser(
        tenant_id=tenant.id,
        user_id=user.id,
        is_gateway_admin=gateway_admin,
    )
    db.add(membership)
    db.commit()
    return membership


def _jwt(
    private_key: str,
    *,
    sub: uuid.UUID | str | None = None,
    is_admin: bool = False,
    tenants: list[uuid.UUID] | None = None,
    permissions: list[str] | None = None,
    tenant_ver: dict[str, int] | None = None,
) -> dict[str, str]:
    now = datetime.now(timezone.utc)
    tenant_ids = tenants or []
    perms = (
        list(permissions)
        if permissions is not None
        else [
            permission
            for tenant_id in tenant_ids
            for permission in (
                f"tenant:{tenant_id}:read",
                f"tenant:{tenant_id}:admin",
            )
        ]
    )
    versions = (
        tenant_ver
        if tenant_ver is not None
        else {str(tenant_id): 0 for tenant_id in tenant_ids}
    )
    token = jwt.encode(
        {
            "sub": str(sub or uuid.uuid4()),
            "type": "access",
            "is_admin": is_admin,
            "permissions": perms,
            "tenant_ver": versions,
            "ver": 0,
            "iss": JWT_ISSUER,
            "aud": ACCESS_TOKEN_AUDIENCE,
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=10)).timestamp()),
        },
        private_key,
        algorithm="RS256",
    )
    return {"Authorization": f"Bearer {token}"}


def _service_headers() -> dict[str, str]:
    return {"X-Service-Token": SERVICE_TOKEN}


def _gateway_item(
    gateway_id: str,
    name: str,
    *,
    last_seen_at: datetime | None = None,
    properties: dict[str, str] | None = None,
) -> api.GatewayListItem:
    item = api.GatewayListItem(
        gateway_id=gateway_id,
        name=name,
        tenant_id="ops",
        properties=properties or {},
    )
    if last_seen_at is not None:
        item.last_seen_at.FromDatetime(last_seen_at)
    return item


def _create_gateway(
    gateway_id: str = GW_ONLINE,
    *,
    name: str = "GW Centro",
    region: str = "AU915",
    frequency: str = "915MHz",
    max_clients: int = 10,
    max_devices: int = 100,
) -> dict:
    response = client.post(
        BASE,
        headers=_service_headers(),
        json={
            "gateway_id": gateway_id,
            "name": name,
            "description": "gateway compartilhado",
            "location": "Sul",
            "region": region,
            "frequency": frequency,
            "max_clients": max_clients,
            "max_devices": max_devices,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


# --- Configuração / allowlist ------------------------------------------------


def test_allowlist_parse_trims_and_ignores_empty_items():
    a, b = uuid.uuid4(), uuid.uuid4()
    parsed = parse_gateway_ops_tenant_allowlist(f"  {a} , ,{b}  ")
    assert parsed == frozenset({a, b})
    assert parse_gateway_ops_tenant_allowlist("") == frozenset()
    assert parse_gateway_ops_tenant_allowlist(None) == frozenset()


def test_allowlist_malformed_uuid_raises_startup_error():
    with pytest.raises(ValueError, match="invalid UUID"):
        parse_gateway_ops_tenant_allowlist(f"{uuid.uuid4()}, not-a-uuid")


def test_settings_validator_rejects_malformed_allowlist():
    with pytest.raises(ValueError, match="invalid UUID"):
        from control_api.config import ControleSettings

        ControleSettings._validate_gateway_ops_tenant_allowlist("bogus")


def test_settings_accepts_gateway_fleet_tenant_ids_env(monkeypatch):
    from control_api.config import ControleSettings

    tenant_id = uuid.uuid4()
    for alias in (
        "GATEWAY_OPS_TENANT_ALLOWLIST",
        "GATEWAY_OPS_ALLOWED_TENANT_IDS",
        "GATEWAY_OPS_TENANT_IDS",
        "OPS_TENANT_ALLOWLIST",
        "gateway_ops_tenant_allowlist",
    ):
        monkeypatch.delenv(alias, raising=False)
    monkeypatch.setenv("GATEWAY_FLEET_TENANT_IDS", str(tenant_id))
    loaded = ControleSettings(_env_file=None)
    assert loaded.gateway_ops_tenant_allowlist == str(tenant_id)
    assert loaded.gateway_ops_tenant_ids == frozenset({tenant_id})


# --- Autorização -------------------------------------------------------------


def test_no_credentials_returns_401():
    response = client.get(BASE)
    assert response.status_code == 401


def test_invalid_service_token_returns_401():
    response = client.get(BASE, headers={"X-Service-Token": "x" * 32})
    assert response.status_code == 401


def test_valid_service_token_passes_without_membership():
    response = client.get(BASE, headers=_service_headers())
    assert response.status_code == 200


def test_global_admin_jwt_passes_without_membership(
    db_session, jwt_private_key
):
    # Sem linha em user/tenant_user: admin global não exige membership.
    headers = _jwt(jwt_private_key, is_admin=True)
    assert client.get(BASE, headers=headers).status_code == 200


def test_common_user_without_gateway_admin_is_403(
    db_session, jwt_private_key, monkeypatch
):
    tenant = _tenant(db_session)
    user = _user(db_session)
    _membership(db_session, tenant, user, gateway_admin=False)
    monkeypatch.setattr(
        settings, "gateway_ops_tenant_allowlist", str(tenant.id)
    )
    headers = _jwt(jwt_private_key, sub=user.id, tenants=[tenant.id])
    response = client.get(BASE, headers=headers)
    assert response.status_code == 403


def test_gateway_admin_in_allowlisted_tenant_passes(
    db_session, jwt_private_key, monkeypatch
):
    tenant = _tenant(db_session)
    user = _user(db_session)
    _membership(db_session, tenant, user, gateway_admin=True)
    monkeypatch.setattr(
        settings, "gateway_ops_tenant_allowlist", str(tenant.id)
    )
    headers = _jwt(jwt_private_key, sub=user.id, tenants=[tenant.id])
    assert client.get(BASE, headers=headers).status_code == 200


def test_gateway_admin_remove_membership_is_403(
    db_session, jwt_private_key, monkeypatch
):
    tenant = _tenant(db_session)
    user = _user(db_session)
    membership = _membership(db_session, tenant, user, gateway_admin=True)
    monkeypatch.setattr(
        settings, "gateway_ops_tenant_allowlist", str(tenant.id)
    )
    headers = _jwt(jwt_private_key, sub=user.id, tenants=[tenant.id])
    assert client.get(BASE, headers=headers).status_code == 200
    db_session.delete(membership)
    db_session.commit()
    assert client.get(BASE, headers=headers).status_code == 403


def test_gateway_admin_stale_tenant_version_is_403(
    db_session, jwt_private_key, monkeypatch
):
    tenant = _tenant(db_session)
    user = _user(db_session)
    _membership(db_session, tenant, user, gateway_admin=True)
    monkeypatch.setattr(
        settings, "gateway_ops_tenant_allowlist", str(tenant.id)
    )
    redis = get_auth_redis()
    redis.set(tenant_version_key(str(user.id), tenant.id), "7")
    try:
        headers = _jwt(
            jwt_private_key,
            sub=user.id,
            tenants=[tenant.id],
            tenant_ver={str(tenant.id): 0},
        )
        assert client.get(BASE, headers=headers).status_code == 403
    finally:
        redis.delete(tenant_version_key(str(user.id), tenant.id))


def test_gateway_admin_tenant_divergent_is_403(
    db_session, jwt_private_key, monkeypatch
):
    tenant_a = _tenant(db_session, "A")
    tenant_b = _tenant(db_session, "B")
    user = _user(db_session)
    _membership(db_session, tenant_a, user, gateway_admin=True)
    monkeypatch.setattr(
        settings, "gateway_ops_tenant_allowlist", str(tenant_a.id)
    )
    # Token com contexto/permissões só do tenant B, vínculo gateway_admin em A.
    headers = _jwt(jwt_private_key, sub=user.id, tenants=[tenant_b.id])
    assert client.get(BASE, headers=headers).status_code == 403


def test_gateway_admin_without_tenant_claims_is_403(
    db_session, jwt_private_key, monkeypatch
):
    tenant = _tenant(db_session)
    user = _user(db_session)
    _membership(db_session, tenant, user, gateway_admin=True)
    monkeypatch.setattr(
        settings, "gateway_ops_tenant_allowlist", str(tenant.id)
    )
    headers = _jwt(
        jwt_private_key,
        sub=user.id,
        tenants=[],
        permissions=[],
        tenant_ver={},
    )
    response = client.get(BASE, headers=headers)
    assert response.status_code == 403


def test_allowlist_empty_is_fail_closed_for_non_admin(
    db_session, jwt_private_key, monkeypatch
):
    tenant = _tenant(db_session)
    user = _user(db_session)
    _membership(db_session, tenant, user, gateway_admin=True)
    monkeypatch.setattr(settings, "gateway_ops_tenant_allowlist", "")
    headers = _jwt(jwt_private_key, sub=user.id, tenants=[tenant.id])
    assert client.get(BASE, headers=headers).status_code == 403
    # Service e admin global continuam funcionando.
    assert client.get(BASE, headers=_service_headers()).status_code == 200
    admin = _jwt(jwt_private_key, is_admin=True)
    assert client.get(BASE, headers=admin).status_code == 200


def test_authorization_does_not_lookup_user_model():
    import control_api.authorization as authz

    assert not hasattr(authz, "User")


def test_forbidden_does_not_leak_404_for_missing_gateway(
    db_session, jwt_private_key
):
    headers = _jwt(jwt_private_key, sub=uuid.uuid4(), is_admin=False)
    response = client.get(f"{BASE}/{GW_ONLINE}", headers=headers)
    assert response.status_code == 403
    assert response.status_code != 404


# --- CRUD / auditoria --------------------------------------------------------


def test_crud_create_list_get_patch_delete_and_audit(db_session):
    created = _create_gateway()
    assert created["gateway_id"] == GW_ONLINE
    assert created["status"] == "never_seen"
    assert created["last_seen_at"] is None
    assert created["region"] == "AU915"
    assert created["frequency"] == "915MHz"
    assert created["max_clients"] == 10
    assert created["max_devices"] == 100

    duplicate = client.post(
        BASE,
        headers=_service_headers(),
        json={"gateway_id": GW_ONLINE, "name": "Duplicado"},
    )
    assert duplicate.status_code == 409

    listing = client.get(BASE, headers=_service_headers())
    assert listing.status_code == 200
    assert [item["gateway_id"] for item in listing.json()] == [GW_ONLINE]

    detail = client.get(f"{BASE}/{GW_ONLINE}", headers=_service_headers())
    assert detail.status_code == 200

    updated = client.patch(
        f"{BASE}/{GW_ONLINE}",
        headers=_service_headers(),
        json={"name": "GW Norte", "frequency": "923MHz", "max_devices": 250},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["name"] == "GW Norte"
    assert updated.json()["frequency"] == "923MHz"
    assert updated.json()["max_devices"] == 250
    assert updated.json()["region"] == "AU915"

    deleted = client.delete(f"{BASE}/{GW_ONLINE}", headers=_service_headers())
    assert deleted.status_code == 204
    missing = client.get(f"{BASE}/{GW_ONLINE}", headers=_service_headers())
    assert missing.status_code == 404

    with Session(bind=engine) as session:
        entries = list(
            session.scalars(
                select(AuditLog)
                .where(AuditLog.resource_type == "gateway")
                .order_by(AuditLog.id)
            ).all()
        )
    assert [(entry.action, entry.resource_id) for entry in entries] == [
        ("create", GW_ONLINE),
        ("update", GW_ONLINE),
        ("delete", GW_ONLINE),
    ]
    assert all(entry.tenant_id is None for entry in entries)
    assert entries[0].actor_type == "service"
    assert entries[1].delta["frequency"] == "923MHz"


@pytest.mark.parametrize(
    "gateway_id",
    [
        "0123456789ABCDEF",
        "0123456789abcde",
        "0123456789abcdef0",
        "zzzzzzzzzzzzzzzz",
        "01234567-89abcdef",
    ],
)
def test_create_rejects_invalid_gateway_id(gateway_id):
    response = client.post(
        BASE,
        headers=_service_headers(),
        json={"gateway_id": gateway_id, "name": "Inválido"},
    )
    assert response.status_code == 422


@pytest.mark.parametrize(
    "body",
    [
        {"name": None},
        {"description": None},
        {"location": None},
        {"region": None},
        {"frequency": None},
        {"max_clients": None},
        {"max_devices": None},
        {"name": "ok", "max_devices": None},
    ],
)
def test_patch_rejects_explicit_null_fields(db_session, body):
    _create_gateway()
    response = client.patch(
        f"{BASE}/{GW_ONLINE}",
        headers=_service_headers(),
        json=body,
    )
    assert response.status_code == 422
    row = db_session.get(GatewayInventory, GW_ONLINE)
    assert row is not None
    assert row.name == "GW Centro"
    assert row.description == "gateway compartilhado"
    assert row.location == "Sul"
    assert row.region == "AU915"
    assert row.frequency == "915MHz"
    assert row.max_clients == 10
    assert row.max_devices == 100
    with Session(bind=engine) as session:
        actions = list(
            session.scalars(
                select(AuditLog.action).where(
                    AuditLog.resource_type == "gateway",
                    AuditLog.resource_id == GW_ONLINE,
                )
            ).all()
        )
    assert actions == ["create"]


def test_patch_and_delete_missing_gateway_return_404():
    patch = client.patch(
        f"{BASE}/{GW_ONLINE}",
        headers=_service_headers(),
        json={"name": "x"},
    )
    delete = client.delete(f"{BASE}/{GW_ONLINE}", headers=_service_headers())
    assert patch.status_code == 404
    assert delete.status_code == 404


# --- Heurística de status / alertas ------------------------------------------


def test_status_heuristic_boundaries():
    now = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)
    assert classify_gateway_status(None, now=now) == "never_seen"
    assert (
        classify_gateway_status(now - timedelta(minutes=15), now=now)
        == "online"
    )
    assert (
        classify_gateway_status(
            now - timedelta(minutes=15, seconds=1), now=now
        )
        == "degraded"
    )
    assert (
        classify_gateway_status(now - timedelta(minutes=60), now=now)
        == "degraded"
    )
    assert (
        classify_gateway_status(
            now - timedelta(minutes=60, seconds=1), now=now
        )
        == "offline"
    )


def test_alert_heuristic_only_degraded_and_offline():
    now = datetime.now(timezone.utc)
    assert alert_for_status(GW_ONLINE, "online", last_seen_at=now) is None
    assert alert_for_status(GW_NEVER, "never_seen", last_seen_at=None) is None
    degraded = alert_for_status(GW_DEGRADED, "degraded", last_seen_at=now)
    offline = alert_for_status(GW_OFFLINE, "offline", last_seen_at=now)
    assert degraded["alert_type"] == "gateway_degraded"
    assert degraded["severity"] == "warning"
    assert offline["alert_type"] == "gateway_offline"
    assert offline["severity"] == "critical"


def test_status_coverage_alerts_and_filters(chirpstack):
    now = datetime.now(timezone.utc)
    _create_gateway(
        GW_ONLINE,
        name="Online",
        region="AU915",
        frequency="915MHz",
        max_clients=10,
        max_devices=100,
    )
    _create_gateway(
        GW_DEGRADED,
        name="Degradado",
        region="AU915",
        frequency="915MHz",
        max_clients=5,
        max_devices=50,
    )
    _create_gateway(
        GW_OFFLINE,
        name="Offline",
        region="EU868",
        frequency="868MHz",
        max_clients=2,
        max_devices=20,
    )
    _create_gateway(
        GW_NEVER,
        name="Nunca visto",
        region="EU868",
        frequency="868MHz",
        max_clients=1,
        max_devices=10,
    )
    chirpstack.gateways = [
        _gateway_item(
            GW_ONLINE, "Online", last_seen_at=now - timedelta(minutes=5)
        ),
        _gateway_item(
            GW_DEGRADED,
            "Degradado",
            last_seen_at=now - timedelta(minutes=30),
        ),
        _gateway_item(
            GW_OFFLINE,
            "Offline",
            last_seen_at=now - timedelta(minutes=120),
        ),
    ]

    status_response = client.get(f"{BASE}/status", headers=_service_headers())
    assert status_response.status_code == 200
    status_body = status_response.json()
    assert status_body == {
        **status_body,
        "total": 4,
        "online": 1,
        "degraded": 1,
        "offline": 1,
        "never_seen": 1,
    }

    coverage = client.get(f"{BASE}/coverage", headers=_service_headers())
    assert coverage.status_code == 200
    body = coverage.json()
    assert body["total_gateways"] == 4
    assert body["by_status"] == {
        "online": 1,
        "degraded": 1,
        "offline": 1,
        "never_seen": 1,
    }
    assert body["by_region"] == {"AU915": 2, "EU868": 2}
    assert body["by_frequency"] == {"915MHz": 2, "868MHz": 2}
    assert body["capacity"] == {"max_clients": 18, "max_devices": 180}
    regions = {item["region"]: item for item in body["regions"]}
    assert regions["AU915"]["online"] == 1
    assert regions["AU915"]["degraded"] == 1
    assert regions["EU868"]["offline"] == 1
    assert regions["EU868"]["never_seen"] == 1

    alerts = client.get(f"{BASE}/alerts", headers=_service_headers())
    assert alerts.status_code == 200
    alert_body = alerts.json()
    assert [item["gateway_id"] for item in alert_body] == [
        GW_OFFLINE,
        GW_DEGRADED,
    ]
    assert {item["severity"] for item in alert_body} == {
        "warning",
        "critical",
    }

    filtered = client.get(
        f"{BASE}?region=EU868&status=offline", headers=_service_headers()
    )
    assert filtered.status_code == 200
    assert [item["gateway_id"] for item in filtered.json()] == [GW_OFFLINE]

    filtered_freq = client.get(
        f"{BASE}?frequency=915MHz", headers=_service_headers()
    )
    assert {item["gateway_id"] for item in filtered_freq.json()} == {
        GW_ONLINE,
        GW_DEGRADED,
    }


def test_inventory_row_persists_locally_without_fk(db_session):
    _create_gateway()
    row = db_session.get(GatewayInventory, GW_ONLINE)
    assert row is not None
    assert row.frequency == "915MHz"

    with engine.connect() as connection:
        fk_count = connection.execute(
            text(
                "SELECT count(*) FROM information_schema.table_constraints "
                "WHERE table_schema = current_schema() "
                "AND table_name = 'gateway_inventory' "
                "AND constraint_type = 'FOREIGN KEY'"
            )
        ).scalar_one()
    assert fk_count == 0


def test_chirpstack_failure_returns_502(chirpstack):
    from linx_shared.core.exceptions import ExternalServiceError

    _create_gateway()
    chirpstack.gateway_error = ExternalServiceError(
        "chirpstack", "list_gateways", "down"
    )
    response = client.get(BASE, headers=_service_headers())
    assert response.status_code == 502


def test_create_chirpstack_failure_does_not_persist_or_audit(chirpstack):
    from linx_shared.core.exceptions import ExternalServiceError

    chirpstack.gateway_error = ExternalServiceError(
        "chirpstack", "list_gateways", "down"
    )
    response = client.post(
        BASE,
        headers=_service_headers(),
        json={"gateway_id": GW_ONLINE, "name": "GW Centro"},
    )
    assert response.status_code == 502
    with Session(bind=engine) as session:
        assert session.get(GatewayInventory, GW_ONLINE) is None
        audits = list(
            session.scalars(
                select(AuditLog).where(AuditLog.resource_type == "gateway")
            ).all()
        )
    assert audits == []

    chirpstack.gateway_error = None
    retry = client.post(
        BASE,
        headers=_service_headers(),
        json={"gateway_id": GW_ONLINE, "name": "GW Centro"},
    )
    assert retry.status_code == 201, retry.text


def test_update_chirpstack_failure_does_not_persist_or_audit(
    chirpstack, db_session
):
    from linx_shared.core.exceptions import ExternalServiceError

    _create_gateway()
    chirpstack.gateway_error = ExternalServiceError(
        "chirpstack", "list_gateways", "down"
    )
    response = client.patch(
        f"{BASE}/{GW_ONLINE}",
        headers=_service_headers(),
        json={"name": "GW Norte"},
    )
    assert response.status_code == 502
    db_session.expire_all()
    row = db_session.get(GatewayInventory, GW_ONLINE)
    assert row is not None
    assert row.name == "GW Centro"
    with Session(bind=engine) as session:
        actions = list(
            session.scalars(
                select(AuditLog.action).where(
                    AuditLog.resource_type == "gateway",
                    AuditLog.resource_id == GW_ONLINE,
                )
            ).all()
        )
    assert actions == ["create"]

    chirpstack.gateway_error = None
    retry = client.patch(
        f"{BASE}/{GW_ONLINE}",
        headers=_service_headers(),
        json={"name": "GW Norte"},
    )
    assert retry.status_code == 200, retry.text
    assert retry.json()["name"] == "GW Norte"
