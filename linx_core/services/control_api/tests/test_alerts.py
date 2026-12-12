"""Testes do endpoint GET /api/v1/alerts (#395)."""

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
from sqlalchemy.orm import Session

from control_api.main import app
from control_api.models import Alert, Rule

SERVICE_TOKEN = "test-service-token-0123456789abcdef"
client = TestClient(app)
BASE_TIME = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)


def _create_user(db: Session) -> User:
    user = User(
        email=f"user-{uuid4()}@example.com",
        password_hash="unused",
        is_admin=False,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def _create_tenant(db: Session, name: str) -> Tenant:
    tenant = Tenant(name=name, description="")
    db.add(tenant)
    db.commit()
    db.refresh(tenant)
    return tenant


def _add_membership(db: Session, tenant: Tenant, user: User) -> TenantUser:
    membership = TenantUser(tenant_id=tenant.id, user_id=user.id)
    db.add(membership)
    db.commit()
    return membership


def _create_rule(db: Session, tenant: Tenant, name: str) -> Rule:
    application = Application(id=uuid4(), tenant_id=tenant.id, name=name)
    db.add(application)
    db.flush()
    rule = Rule(
        tenant_id=tenant.id,
        application_id=application.id,
        sensor_field="temperature",
        operator=">",
        threshold=50.0,
        action_type="telegram",
    )
    db.add(rule)
    db.commit()
    db.refresh(rule)
    return rule


def _create_alert(
    db: Session, rule: Rule, *, minutes: int, dev_eui: str = "AABBCCDDEEFF0011"
) -> Alert:
    alert = Alert(
        rule_id=rule.id,
        dev_eui=dev_eui,
        triggered_at=BASE_TIME + timedelta(minutes=minutes),
        message=f"temperature > 50.0 ({minutes})",
    )
    db.add(alert)
    db.commit()
    db.refresh(alert)
    return alert


def _auth(
    jwt_private_key: str,
    user: User | None,
    *,
    is_admin: bool = False,
    permissions: list[str] | None = None,
) -> dict[str, str]:
    now = datetime.now(timezone.utc)
    claims = {
        "sub": str(user.id) if user is not None else str(uuid4()),
        "type": "access",
        "is_admin": is_admin,
        "permissions": permissions or [],
        "iss": JWT_ISSUER,
        "aud": ACCESS_TOKEN_AUDIENCE,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=5)).timestamp()),
    }
    token = jwt.encode(claims, jwt_private_key, algorithm="RS256")
    return {"Authorization": f"Bearer {token}"}


SERVICE_HEADERS = {"X-Service-Token": SERVICE_TOKEN}


def test_service_token_lists_all_alerts_desc(db_session: Session):
    tenant = _create_tenant(db_session, "ACME")
    rule = _create_rule(db_session, tenant, "Fábrica")
    older = _create_alert(db_session, rule, minutes=0)
    newer = _create_alert(db_session, rule, minutes=5)

    response = client.get("/api/v1/alerts", headers=SERVICE_HEADERS)

    assert response.status_code == 200
    payload = response.json()
    assert [item["id"] for item in payload] == [
        str(newer.id),
        str(older.id),
    ]
    assert payload[0]["rule_id"] == str(rule.id)
    assert payload[0]["dev_eui"] == "AABBCCDDEEFF0011"
    assert payload[0]["message"] == newer.message
    triggered = datetime.fromisoformat(payload[0]["triggered_at"])
    assert triggered == newer.triggered_at
    assert triggered.utcoffset() == timedelta(0)


def test_global_admin_sees_alerts_of_all_tenants(
    db_session: Session, jwt_private_key: str
):
    admin = _create_user(db_session)
    tenant_a = _create_tenant(db_session, "Tenant A")
    tenant_b = _create_tenant(db_session, "Tenant B")
    rule_a = _create_rule(db_session, tenant_a, "App A")
    rule_b = _create_rule(db_session, tenant_b, "App B")
    alert_a = _create_alert(db_session, rule_a, minutes=1)
    alert_b = _create_alert(db_session, rule_b, minutes=2)

    # Admin global sem qualquer vínculo em tenant_user: vê todos os alertas.
    response = client.get(
        "/api/v1/alerts",
        headers=_auth(jwt_private_key, admin, is_admin=True),
    )

    assert response.status_code == 200
    assert {item["id"] for item in response.json()} == {
        str(alert_a.id),
        str(alert_b.id),
    }


def test_member_sees_only_own_tenant(
    db_session: Session, jwt_private_key: str
):
    member = _create_user(db_session)
    tenant_a = _create_tenant(db_session, "Tenant A")
    tenant_b = _create_tenant(db_session, "Tenant B")
    _add_membership(db_session, tenant_a, member)
    rule_a = _create_rule(db_session, tenant_a, "App A")
    rule_b = _create_rule(db_session, tenant_b, "App B")
    alert_a = _create_alert(db_session, rule_a, minutes=1)
    _create_alert(db_session, rule_b, minutes=2)

    response = client.get(
        "/api/v1/alerts",
        headers=_auth(
            jwt_private_key,
            member,
            permissions=[f"tenant:{tenant_a.id}:read"],
        ),
    )

    assert response.status_code == 200
    assert [item["id"] for item in response.json()] == [str(alert_a.id)]


def test_user_without_membership_gets_403(
    db_session: Session, jwt_private_key: str
):
    member = _create_user(db_session)

    response = client.get(
        "/api/v1/alerts", headers=_auth(jwt_private_key, member)
    )

    assert response.status_code == 403
    assert response.json() == {"detail": "Tenant access denied"}


def test_requires_authentication():
    response = client.get("/api/v1/alerts")

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


@pytest.mark.parametrize(
    "params",
    [
        {"skip": -1},
        {"skip": 10001},
        {"limit": 0},
        {"limit": 201},
    ],
)
def test_rejects_out_of_range_pagination(params: dict[str, int]):
    response = client.get(
        "/api/v1/alerts", params=params, headers=SERVICE_HEADERS
    )

    assert response.status_code == 422


def test_accepts_limit_boundary(db_session: Session):
    tenant = _create_tenant(db_session, "ACME")
    _create_rule(db_session, tenant, "Fábrica")

    response = client.get(
        "/api/v1/alerts", params={"limit": 200}, headers=SERVICE_HEADERS
    )

    assert response.status_code == 200


def test_pagination_uses_skip_and_limit(db_session: Session):
    tenant = _create_tenant(db_session, "ACME")
    rule = _create_rule(db_session, tenant, "Fábrica")
    created = [
        _create_alert(db_session, rule, minutes=minutes)
        for minutes in range(5)
    ]

    first = client.get(
        "/api/v1/alerts?skip=0&limit=2", headers=SERVICE_HEADERS
    )
    second = client.get(
        "/api/v1/alerts?skip=2&limit=2", headers=SERVICE_HEADERS
    )

    assert first.status_code == 200
    assert second.status_code == 200
    assert len(first.json()) == 2
    assert len(second.json()) == 2
    first_ids = {item["id"] for item in first.json()}
    second_ids = {item["id"] for item in second.json()}
    assert first_ids.isdisjoint(second_ids)
    # Sem ``since`` a ordem é DESC: as duas páginas cobrem os 4 mais novos
    # (sem buracos nem duplicatas entre elas).
    assert first_ids | second_ids == {str(a.id) for a in created[1:]}


def test_ordering_tiebreak_by_id_desc(db_session: Session):
    tenant = _create_tenant(db_session, "ACME")
    rule = _create_rule(db_session, tenant, "Fábrica")
    first = _create_alert(db_session, rule, minutes=0)
    second = _create_alert(db_session, rule, minutes=0)

    response = client.get("/api/v1/alerts", headers=SERVICE_HEADERS)

    assert response.status_code == 200
    expected = sorted([str(first.id), str(second.id)], reverse=True)
    assert [item["id"] for item in response.json()] == expected


def test_since_is_inclusive(db_session: Session):
    tenant = _create_tenant(db_session, "ACME")
    rule = _create_rule(db_session, tenant, "Fábrica")
    _create_alert(db_session, rule, minutes=0)
    boundary = _create_alert(db_session, rule, minutes=5)

    response = client.get(
        "/api/v1/alerts",
        params={"since": boundary.triggered_at.isoformat()},
        headers=SERVICE_HEADERS,
    )

    assert response.status_code == 200
    assert [item["id"] for item in response.json()] == [str(boundary.id)]


def test_since_window_larger_than_limit_is_paginated_without_loss(
    db_session: Session,
):
    tenant = _create_tenant(db_session, "ACME")
    rule = _create_rule(db_session, tenant, "Fábrica")
    created = [
        _create_alert(db_session, rule, minutes=minutes)
        for minutes in range(5)
    ]
    since = created[0].triggered_at.isoformat()

    seen: list[str] = []
    for skip in range(0, 5, 2):
        response = client.get(
            "/api/v1/alerts",
            params={"since": since, "skip": skip, "limit": 2},
            headers=SERVICE_HEADERS,
        )
        assert response.status_code == 200
        page = response.json()
        # Com `since`, a ordem é ASC (mais antigo primeiro) para o `limit`
        # cortar o lado novo e o cliente alcançar o atraso sem pular itens.
        page_minutes = [item["message"] for item in page]
        seen.extend(item["id"] for item in page)
        assert page_minutes == sorted(page_minutes)

    # Nenhum alerta da janela fica de fora (inclusive com janela > limit).
    assert set(seen) == {str(a.id) for a in created}
    assert len(seen) == len(set(seen))  # sem duplicatas


def test_since_without_timezone_is_rejected(db_session: Session):
    response = client.get(
        "/api/v1/alerts",
        params={"since": "2026-12-10T12:00:00"},
        headers=SERVICE_HEADERS,
    )

    assert response.status_code == 422
    assert response.json() == {
        "detail": "since must include a timezone offset"
    }
