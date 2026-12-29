"""Testes de billing/metering por tenant (#457)."""

from __future__ import annotations

import asyncio
import csv
import io
import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import jwt
import pytest
from chirpstack_api import api
from fastapi.testclient import TestClient
from linx_shared.auth import ACCESS_TOKEN_AUDIENCE, JWT_ISSUER
from linx_shared.db.base import SessionLocal, engine
from linx_shared.models.application import Application
from linx_shared.models.device import Device
from linx_shared.models.network_connection import NetworkConnection
from linx_shared.models.tenant import Tenant
from linx_shared.models.tenant_quota import (
    QUOTA_API_REQUESTS_PER_DAY,
    QUOTA_DEVICES,
    QUOTA_DOWNLINKS_PER_DAY,
    QUOTA_STORAGE_BYTES,
    QUOTA_UPLINKS_PER_DAY,
    TenantQuota,
)
from linx_shared.models.usage import (
    USAGE_API_REQUESTS,
    USAGE_BYTES_UPLINK,
    USAGE_DOWNLINKS,
    USAGE_STORAGE_BYTES,
    USAGE_UPLINKS,
    USAGE_WEBHOOK_DELIVERIES,
    UsageDaily,
)
from linx_shared.observability.emf import EmfEmitter
from linx_shared.observability.metrics import (
    METRIC_CATALOG,
    METRIC_USAGE_UPLINKS,
    METRIC_USAGE_WRITE_FAILED,
    SERVICE_CONTROL_API,
)
from linx_shared.security.secrets import (
    generate_ingest_token,
    hash_ingest_token,
)
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from control_api.config import settings
from control_api.dependencies import (
    get_canonical_publisher,
    get_chirpstack_client,
)
from control_api.main import app
from control_api.models import AuditLog
from control_api.services import audit_service, metering
from control_api.services import plan_limits as plan_limits_module
from control_api.services.plan_limits import (
    PlanLimitError,
    check_plan_limit,
)
from tests.fakes import FakeChirpStackClient

SERVICE_TOKEN = "test-service-token-0123456789abcdef"
client = TestClient(app)
PROFILE_ID = "11111111-1111-4111-8111-111111111111"
DEV_EUI = "0102030405060708"


@pytest.fixture(autouse=True)
def _metering_own_session(monkeypatch):
    """Escrita de uso em conexão própria (como em produção) + limpeza."""
    monkeypatch.setattr(
        metering,
        "_session_factory",
        lambda: Session(bind=engine),
    )

    def audit_factory():
        return Session(bind=engine)

    monkeypatch.setattr(audit_service, "_session_factory", audit_factory)
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM usage_daily"))
        conn.execute(text("DELETE FROM usage_event"))
    yield
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM usage_daily"))
        conn.execute(text("DELETE FROM usage_event"))


class FakePublisher:
    def __init__(self) -> None:
        self.events: list[object] = []

    def publish(self, event) -> None:
        self.events.append(event)


@pytest.fixture
def publisher():
    fake = FakePublisher()
    app.dependency_overrides[get_canonical_publisher] = lambda: fake
    yield fake
    app.dependency_overrides.pop(get_canonical_publisher, None)


def _new_tenant_app(
    db: Session,
    *,
    plan: str = "free",
    name: str = "ACME",
) -> tuple[Tenant, Application]:
    tenant = Tenant(
        id=uuid.uuid4(),
        name=name,
        description="",
        plan=plan,
        tags={"plan": plan},
    )
    application = Application(id=uuid.uuid4(), tenant_id=tenant.id, name="App")
    db.add_all([tenant, application])
    db.commit()
    return tenant, application


def _jwt(
    private_key: str,
    *,
    tenant_id: uuid.UUID | None = None,
    permissions: list[str] | None = None,
    is_admin: bool = False,
) -> dict[str, str]:
    now = datetime.now(timezone.utc)
    resolved = list(permissions or [])
    if tenant_id is not None and not resolved:
        resolved = [f"tenant:{tenant_id}:admin"]
    token = jwt.encode(
        {
            "sub": str(uuid.uuid4()),
            "type": "access",
            "is_admin": is_admin,
            "permissions": resolved,
            "iss": JWT_ISSUER,
            "aud": ACCESS_TOKEN_AUDIENCE,
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=10)).timestamp()),
        },
        private_key,
        algorithm="RS256",
    )
    return {"Authorization": f"Bearer {token}"}


def _usage_value(
    tenant_id: uuid.UUID, app_id: uuid.UUID, metric: str, day: date
) -> int | None:
    with Session(bind=engine) as session:
        return session.scalar(
            select(UsageDaily.value).where(
                UsageDaily.tenant_id == tenant_id,
                UsageDaily.app_id == app_id,
                UsageDaily.metric == metric,
                UsageDaily.day == day,
            )
        )


def _stream_emitter() -> tuple[EmfEmitter, io.StringIO]:
    stream = io.StringIO()
    return (
        EmfEmitter(SERVICE_CONTROL_API, stream=stream),
        stream,
    )


def test_record_usage_upsert_idempotent_and_emf(monkeypatch):
    emitter, stream = _stream_emitter()
    monkeypatch.setattr(metering, "_emitter", emitter)
    tenant_id, app_id = uuid.uuid4(), uuid.uuid4()
    day = date(2026, 12, 28)

    assert (
        metering.record_usage(
            tenant_id=tenant_id,
            app_id=app_id,
            metric=USAGE_UPLINKS,
            delta=2,
            event_id="uplink:abc",
            day=day,
        )
        is True
    )
    assert (
        metering.record_usage(
            tenant_id=tenant_id,
            app_id=app_id,
            metric=USAGE_UPLINKS,
            delta=2,
            event_id="uplink:abc",
            day=day,
        )
        is False
    )
    assert (
        metering.record_usage(
            tenant_id=tenant_id,
            app_id=app_id,
            metric=USAGE_UPLINKS,
            delta=3,
            event_id="uplink:def",
            day=day,
        )
        is True
    )
    # Mesmo event_id pode alimentar outra métrica (claim por event+metric).
    assert (
        metering.record_usage(
            tenant_id=tenant_id,
            app_id=app_id,
            metric=USAGE_BYTES_UPLINK,
            delta=100,
            event_id="uplink:def",
            day=day,
        )
        is True
    )
    assert _usage_value(tenant_id, app_id, USAGE_UPLINKS, day) == 5
    assert _usage_value(tenant_id, app_id, USAGE_BYTES_UPLINK, day) == 100
    lines = [
        json.loads(line)
        for line in stream.getvalue().splitlines()
        if line.strip()
    ]
    assert len(lines) == 3
    first = lines[0]
    assert first[METRIC_USAGE_UPLINKS] == 2
    assert first["Service"] == SERVICE_CONTROL_API
    assert first["TenantId"] == str(tenant_id)
    assert first["AppId"] == str(app_id)
    assert METRIC_USAGE_UPLINKS in METRIC_CATALOG


def test_utc_day_rollover_and_storage_gauge_set_absolute():
    tenant_id, app_id = uuid.uuid4(), uuid.uuid4()
    before = datetime(2026, 12, 28, 23, 59, tzinfo=timezone.utc)
    after = datetime(2026, 12, 29, 0, 1, tzinfo=timezone.utc)
    metering.record_usage(
        tenant_id=tenant_id,
        app_id=app_id,
        metric=USAGE_UPLINKS,
        delta=1,
        event_id="before",
        now=before,
    )
    metering.record_usage(
        tenant_id=tenant_id,
        app_id=app_id,
        metric=USAGE_UPLINKS,
        delta=1,
        event_id="after",
        now=after,
    )
    assert (
        _usage_value(tenant_id, app_id, USAGE_UPLINKS, date(2026, 12, 28)) == 1
    )
    assert (
        _usage_value(tenant_id, app_id, USAGE_UPLINKS, date(2026, 12, 29)) == 1
    )

    # Storage é gauge: SET absoluto, nunca soma.
    day = date(2026, 12, 29)
    assert metering.record_storage_gauge(
        tenant_id=tenant_id,
        app_id=app_id,
        value=1000,
        day=day,
    )
    assert metering.record_storage_gauge(
        tenant_id=tenant_id,
        app_id=app_id,
        value=400,
        day=day,
    )
    assert _usage_value(tenant_id, app_id, USAGE_STORAGE_BYTES, day) == 400
    # Offset não-UTC converte para o dia UTC canónico.
    localized = datetime(
        2026, 12, 29, 1, 0, tzinfo=timezone(timedelta(hours=2))
    )
    assert metering.utc_day(localized) == date(2026, 12, 28)


def test_storage_gauge_collector_absolute_and_midnight_schedule():
    tenant_id, app_id = uuid.uuid4(), uuid.uuid4()
    values = [1234]

    def source():
        return [(tenant_id, app_id, values[0])]

    collector = metering.StorageGaugeCollector(source)
    now = datetime(2026, 12, 29, 23, 59, 30, tzinfo=timezone.utc)
    assert collector.snapshot_once(now=now) == 1
    assert (
        _usage_value(
            tenant_id, app_id, USAGE_STORAGE_BYTES, date(2026, 12, 29)
        )
        == 1234
    )
    values[0] = 99
    assert collector.snapshot_once(now=now) == 1
    assert (
        _usage_value(
            tenant_id, app_id, USAGE_STORAGE_BYTES, date(2026, 12, 29)
        )
        == 99
    )
    assert metering.seconds_until_utc_midnight(now) == 30.0


def test_concurrent_upsert_no_lost_updates():
    tenant_id, app_id = uuid.uuid4(), uuid.uuid4()
    day = date(2026, 12, 28)

    def worker(index: int) -> bool:
        return metering.record_usage(
            tenant_id=tenant_id,
            app_id=app_id,
            metric=USAGE_UPLINKS,
            delta=1,
            event_id=f"concurrent:{index}",
            day=day,
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(worker, range(20)))
    assert all(results)
    assert _usage_value(tenant_id, app_id, USAGE_UPLINKS, day) == 20


def test_record_usage_best_effort_failure_logs_and_emits(monkeypatch, caplog):
    emitter, stream = _stream_emitter()
    monkeypatch.setattr(metering, "_emitter", emitter)

    class BrokenSession:
        def execute(self, *args, **kwargs):
            raise RuntimeError("db down")

        def rollback(self):
            return None

        def close(self):
            return None

    monkeypatch.setattr(metering, "_session_factory", lambda: BrokenSession())
    with caplog.at_level("ERROR", logger="control_api.services.metering"):
        result = metering.record_usage(
            tenant_id=uuid.uuid4(),
            app_id=uuid.uuid4(),
            metric=USAGE_UPLINKS,
            delta=1,
            event_id="fail:1",
        )
    assert result is False
    assert "usage.write_failed" in caplog.text
    lines = [
        json.loads(line)
        for line in stream.getvalue().splitlines()
        if line.strip()
    ]
    assert any(line.get(METRIC_USAGE_WRITE_FAILED) == 1 for line in lines)


def test_usage_routes_isolation_and_period(db_session, jwt_private_key):
    tenant_a, app_a = _new_tenant_app(db_session, name="Tenant A")
    tenant_b, app_b = _new_tenant_app(db_session, name="Tenant B")
    metering.record_usage(
        tenant_id=tenant_a.id,
        app_id=app_a.id,
        metric=USAGE_UPLINKS,
        delta=7,
        event_id="a:1",
        day=date(2026, 12, 1),
    )
    metering.record_usage(
        tenant_id=tenant_a.id,
        app_id=app_a.id,
        metric=USAGE_UPLINKS,
        delta=3,
        event_id="a:2",
        day=date(2026, 12, 2),
    )
    metering.record_usage(
        tenant_id=tenant_b.id,
        app_id=app_b.id,
        metric=USAGE_UPLINKS,
        delta=99,
        event_id="b:1",
        day=date(2026, 12, 1),
    )
    headers_a = _jwt(jwt_private_key, tenant_id=tenant_a.id)

    response = client.get(
        f"/api/v1/tenant/{tenant_a.id}/usage?period=2026-12",
        headers=headers_a,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["tenant_id"] == str(tenant_a.id)
    assert body["plan"] == "free"
    assert body["totals"]["uplinks"] == 10
    assert body["by_app"] == [
        {"app_id": str(app_a.id), "metrics": {"uplinks": 10}}
    ]
    assert str(app_b.id) not in response.text
    assert str(tenant_b.id) not in response.text

    other_app = client.get(
        f"/api/v1/tenant/{tenant_a.id}/usage?period=2026-12"
        f"&app_id={app_b.id}",
        headers=headers_a,
    )
    assert other_app.status_code == 404

    forbidden = client.get(
        f"/api/v1/tenant/{tenant_b.id}/usage?period=2026-12",
        headers=headers_a,
    )
    assert forbidden.status_code == 403

    bad_period = client.get(
        f"/api/v1/tenant/{tenant_a.id}/usage?period=2026-13",
        headers=headers_a,
    )
    assert bad_period.status_code == 422
    bad_metric = client.get(
        f"/api/v1/tenant/{tenant_a.id}/usage?metric=unknown",
        headers=headers_a,
    )
    assert bad_metric.status_code == 422


def test_usage_export_jsonl_csv_and_audit(db_session, jwt_private_key):
    tenant, application = _new_tenant_app(db_session, name="Export")
    metering.record_usage(
        tenant_id=tenant.id,
        app_id=application.id,
        metric=USAGE_UPLINKS,
        delta=4,
        event_id="export:1",
        day=date(2026, 12, 10),
    )
    headers = _jwt(jwt_private_key, tenant_id=tenant.id)

    csv_response = client.get(
        f"/api/v1/tenant/{tenant.id}/usage/export"
        "?since=2026-12-01&until=2026-12-31&limit=100&format=csv",
        headers=headers,
    )
    assert csv_response.status_code == 200, csv_response.text
    assert "text/csv" in csv_response.headers["content-type"]
    rows = list(csv.DictReader(io.StringIO(csv_response.text)))
    assert rows == [
        {
            "day": "2026-12-10",
            "tenant_id": str(tenant.id),
            "app_id": str(application.id),
            "metric": "uplinks",
            "value": "4",
        }
    ]

    jsonl_response = client.get(
        "/api/v1/admin/billing/usage/export"
        f"?tenant_id={tenant.id}&since=2026-12-01&until=2026-12-31"
        "&limit=100&format=jsonl",
        headers={"X-Service-Token": SERVICE_TOKEN},
    )
    assert jsonl_response.status_code == 200, jsonl_response.text
    lines = [
        json.loads(line)
        for line in jsonl_response.text.splitlines()
        if line.strip()
    ]
    assert lines[0]["metric"] == "uplinks"
    assert lines[0]["value"] == 4

    with Session(bind=engine) as session:
        export_rows = list(
            session.scalars(
                select(AuditLog).where(
                    AuditLog.tenant_id == tenant.id,
                    AuditLog.action == "export",
                    AuditLog.resource_type == "usage",
                )
            )
        )
    assert len(export_rows) == 2
    assert {row.delta["format"] for row in export_rows} == {
        "csv",
        "jsonl",
    }


def test_plan_change_audited_immediate_and_no_retroactive_recalc(
    db_session,
):
    tenant, application = _new_tenant_app(
        db_session, plan="standard", name="Plan"
    )
    today = metering.utc_day()
    metering.record_usage(
        tenant_id=tenant.id,
        app_id=application.id,
        metric=USAGE_UPLINKS,
        delta=1500,
        event_id="plan:1",
        day=today,
    )
    response = client.patch(
        f"/api/v1/admin/tenants/{tenant.id}/plan",
        headers={"X-Service-Token": SERVICE_TOKEN},
        json={"plan": "free"},
    )
    assert response.status_code == 200, response.text
    assert response.json() == {
        "tenant_id": str(tenant.id),
        "plan": "free",
        "previous_plan": "standard",
    }
    # Uso diário já registrado não é recalculado.
    assert (
        _usage_value(tenant.id, application.id, USAGE_UPLINKS, today) == 1500
    )
    usage = client.get(
        f"/api/v1/tenant/{tenant.id}/usage",
        headers={"X-Service-Token": SERVICE_TOKEN},
    )
    assert usage.status_code == 200
    body = usage.json()
    assert body["plan"] == "free"
    assert body["totals"]["uplinks"] == 1500
    limit_view = next(
        item
        for item in body["limits"]
        if item["resource"] == QUOTA_UPLINKS_PER_DAY
    )
    assert limit_view["limit"] == 1000
    assert limit_view["current"] == 1500
    assert limit_view["exceeded"] is True

    invalid = client.patch(
        f"/api/v1/admin/tenants/{tenant.id}/plan",
        headers={"X-Service-Token": SERVICE_TOKEN},
        json={"plan": "enterprise"},
    )
    assert invalid.status_code == 422

    with Session(bind=engine) as session:
        audit = session.scalar(
            select(AuditLog).where(
                AuditLog.tenant_id == tenant.id,
                AuditLog.action == "plan_change",
            )
        )
    assert audit is not None
    assert audit.delta["from"] == "standard"
    assert audit.delta["to"] == "free"


def _ingest_context(db: Session, *, plan: str = "free"):
    tenant, application = _new_tenant_app(db, plan=plan)
    token = generate_ingest_token()
    connection = NetworkConnection(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        app_id=application.id,
        name="TTN",
        provider_type="ttn",
        config_encrypted=None,
        ingest_token_hash=hash_ingest_token(token, settings.linx_key_pepper),
        is_default=True,
        status="active",
    )
    db.add(connection)
    db.flush()
    device = Device(
        dev_eui=DEV_EUI,
        app_id=application.id,
        device_profile_id=uuid.uuid4(),
        join_eui="0011223344556677",
        app_key=b"encrypted",
        network_connection_id=connection.id,
    )
    db.add(device)
    db.commit()
    return SimpleNamespace(
        tenant=tenant,
        application=application,
        connection=connection,
        token=token,
        device=device,
    )


def _ttn_payload() -> dict:
    return {
        "end_device_ids": {"device_id": "s1", "dev_eui": DEV_EUI},
        "received_at": "2026-12-28T12:00:00Z",
        "uplink_message": {
            "frm_payload": "AQIDBA==",
            "decoded_payload": {"temperature": 21.5},
        },
    }


def test_ingest_warning_80_block_100_and_rejected_not_counted(
    db_session, publisher
):
    ctx = _ingest_context(db_session)
    db_session.add(
        TenantQuota(
            tenant_id=ctx.tenant.id,
            resource=QUOTA_UPLINKS_PER_DAY,
            limit=5,
        )
    )
    db_session.commit()
    url = f"/api/v1/ingest/v1/ttn/{ctx.connection.id}"
    headers = {"Authorization": f"Bearer {ctx.token}"}

    responses = [
        client.post(url, json=_ttn_payload(), headers=headers)
        for _ in range(6)
    ]
    assert [item.status_code for item in responses] == [
        202,
        202,
        202,
        202,
        202,
        429,
    ]
    assert "X-Usage-Warning" in responses[3].headers
    assert "X-Usage-Warning" in responses[4].headers
    assert len(publisher.events) == 5
    assert (
        _usage_value(
            ctx.tenant.id,
            ctx.application.id,
            USAGE_UPLINKS,
            metering.utc_day(),
        )
        == 5
    )
    blocked = responses[5]
    assert blocked.json() == {
        "code": "plan_limit_exceeded",
        "resource": QUOTA_UPLINKS_PER_DAY,
        "limit": 5,
        "current": 5,
        "plan": "free",
    }
    assert "Retry-After" not in blocked.headers
    rejected = client.post(url, json=_ttn_payload(), headers=headers)
    assert rejected.status_code == 429
    assert len(publisher.events) == 5
    assert (
        _usage_value(
            ctx.tenant.id,
            ctx.application.id,
            USAGE_UPLINKS,
            metering.utc_day(),
        )
        == 5
    )


def test_ingest_warning_header_at_80_percent(db_session, publisher):
    ctx = _ingest_context(db_session)
    db_session.add(
        TenantQuota(
            tenant_id=ctx.tenant.id,
            resource=QUOTA_UPLINKS_PER_DAY,
            limit=5,
        )
    )
    db_session.commit()
    url = f"/api/v1/ingest/v1/ttn/{ctx.connection.id}"
    headers = {"Authorization": f"Bearer {ctx.token}"}
    for _ in range(4):
        response = client.post(url, json=_ttn_payload(), headers=headers)
        assert response.status_code == 202
    assert "X-Usage-Warning" in response.headers
    assert "uplinks_per_day=4/5" in response.headers["X-Usage-Warning"]
    with Session(bind=engine) as session:
        warnings = list(
            session.scalars(
                select(AuditLog).where(
                    AuditLog.tenant_id == ctx.tenant.id,
                    AuditLog.action == "usage.threshold_warning",
                )
            )
        )
    assert len(warnings) == 1
    assert warnings[0].delta["resource"] == QUOTA_UPLINKS_PER_DAY


def test_ingest_blocked_by_storage_gauge_never_publishes(
    db_session, publisher
):
    ctx = _ingest_context(db_session)
    db_session.add(
        TenantQuota(
            tenant_id=ctx.tenant.id,
            resource=QUOTA_STORAGE_BYTES,
            limit=100,
        )
    )
    db_session.commit()
    metering.record_storage_gauge(
        tenant_id=ctx.tenant.id,
        app_id=ctx.application.id,
        value=100,
        day=metering.utc_day(),
    )
    response = client.post(
        f"/api/v1/ingest/v1/ttn/{ctx.connection.id}",
        json=_ttn_payload(),
        headers={"Authorization": f"Bearer {ctx.token}"},
    )
    assert response.status_code == 429
    assert response.json()["code"] == "plan_limit_exceeded"
    assert response.json()["resource"] == QUOTA_STORAGE_BYTES
    assert publisher.events == []
    assert (
        _usage_value(
            ctx.tenant.id,
            ctx.application.id,
            USAGE_UPLINKS,
            metering.utc_day(),
        )
        is None
    )


def test_grandfathering_existing_devices_not_deleted_new_blocked(
    db_session, monkeypatch
):
    tenant, application = _new_tenant_app(db_session, name="Legacy")
    db_session.add_all(
        [
            Device(
                dev_eui=f"{index:016x}",
                app_id=application.id,
                device_profile_id=uuid.UUID(PROFILE_ID),
                join_eui="0011223344556677",
                app_key=b"key",
            )
            for index in range(3)
        ]
    )
    db_session.commit()
    monkeypatch.setitem(
        plan_limits_module.PLAN_LIMITS["free"], QUOTA_DEVICES, 2
    )
    fake = FakeChirpStackClient()
    fake.profiles = [api.DeviceProfileListItem(id=PROFILE_ID, name="perfil")]
    app.dependency_overrides[get_chirpstack_client] = lambda: fake
    try:
        created = client.post(
            "/api/v1/devices",
            headers={"X-Service-Token": SERVICE_TOKEN},
            json={
                "dev_eui": "aabbccddeeff0011",
                "app_id": str(application.id),
                "join_eui": "0011223344556677",
                "app_key": "00112233445566778899aabbccddeeff",
                "device_profile_id": PROFILE_ID,
            },
        )
    finally:
        app.dependency_overrides.pop(get_chirpstack_client, None)
    assert created.status_code == 429
    assert created.json()["code"] == "plan_limit_exceeded"
    assert created.json()["resource"] == QUOTA_DEVICES
    assert created.json()["current"] == 3

    listed = client.get(
        f"/api/v1/devices?app_id={application.id}",
        headers={"X-Service-Token": SERVICE_TOKEN},
    )
    assert listed.status_code == 200
    assert len(listed.json()) == 3
    first_id = listed.json()[0]["id"]
    deleted = client.delete(
        f"/api/v1/devices/{first_id}",
        headers={"X-Service-Token": SERVICE_TOKEN},
    )
    assert deleted.status_code == 204


def test_downlink_plan_limit_warning_and_no_usage_on_reject(
    external_context,
):
    external_context.db.add(
        TenantQuota(
            tenant_id=external_context.tenant.id,
            resource=QUOTA_DOWNLINKS_PER_DAY,
            limit=1,
        )
    )
    external_context.db.add(
        Device(
            id=uuid.uuid4(),
            dev_eui=DEV_EUI,
            app_id=external_context.application.id,
            device_profile_id=uuid.uuid4(),
            join_eui="0011223344556677",
            app_key=b"key",
        )
    )
    external_context.db.commit()
    credential = external_context.credential(["downlinks:write"])
    url = (
        f"/internal/v1/apps/{external_context.application.id}"
        f"/devices/{DEV_EUI}/downlinks"
    )
    first = client.post(
        url,
        headers=external_context.headers(credential),
        json={"payload": "AQID", "f_port": 10},
    )
    assert first.status_code == 202, first.text
    assert "X-Usage-Warning" in first.headers
    second = client.post(
        url,
        headers=external_context.headers(credential),
        json={"payload": "AQID", "f_port": 10},
    )
    assert second.status_code == 429
    assert second.json()["code"] == "plan_limit_exceeded"
    assert second.json()["resource"] == QUOTA_DOWNLINKS_PER_DAY
    assert len(external_context.chirpstack.enqueued) == 1
    day = metering.utc_day()
    assert (
        _usage_value(
            external_context.tenant.id,
            external_context.application.id,
            USAGE_DOWNLINKS,
            day,
        )
        == 1
    )


def test_external_api_request_warning_and_block(external_context):
    external_context.db.add(
        TenantQuota(
            tenant_id=external_context.tenant.id,
            resource=QUOTA_API_REQUESTS_PER_DAY,
            limit=5,
        )
    )
    external_context.db.commit()
    credential, full_key = external_context.service.create(
        external_context.db,
        application_id=external_context.application.id,
        name="Integração",
        scopes=["apps:read"],
        expires_at=None,
        created_by=None,
    )
    url = f"/api/v1/ext/v1/apps/{external_context.application.id}"
    headers = {"Authorization": f"Bearer {full_key}"}
    responses = [client.get(url, headers=headers) for _ in range(6)]
    assert [item.status_code for item in responses] == [
        200,
        200,
        200,
        200,
        200,
        429,
    ]
    assert "X-Usage-Warning" in responses[3].headers
    assert responses[5].json()["code"] == "plan_limit_exceeded"
    assert responses[5].json()["resource"] == QUOTA_API_REQUESTS_PER_DAY
    day = metering.utc_day()
    assert (
        _usage_value(
            external_context.tenant.id,
            external_context.application.id,
            USAGE_API_REQUESTS,
            day,
        )
        == 5
    )


def test_internal_usage_event_callback_idempotent(external_context):
    event_id = f"webhook_delivery:{external_context.application.id}:x:y"
    url = (
        f"/internal/v1/applications/{external_context.application.id}"
        "/usage-events"
    )
    headers = {
        "X-Edge-Service-Token": external_context.headers(
            external_context.credential(["apps:read"])
        )["X-Edge-Service-Token"],
        "X-Linx-App-Id": str(external_context.application.id),
    }
    payload = {
        "event_id": event_id,
        "metric": USAGE_WEBHOOK_DELIVERIES,
        "delta": 1,
    }
    first = client.post(url, headers=headers, json=payload)
    assert first.status_code == 202, first.text
    assert first.json() == {"accepted": True, "recorded": True}
    second = client.post(url, headers=headers, json=payload)
    assert second.status_code == 202
    assert second.json() == {"accepted": True, "recorded": False}
    assert (
        _usage_value(
            external_context.tenant.id,
            external_context.application.id,
            USAGE_WEBHOOK_DELIVERIES,
            metering.utc_day(),
        )
        == 1
    )


def test_plan_limit_error_direct_checks():
    with SessionLocal() as session:
        tenant, application = _new_tenant_app(session, name="Direct")
        session.add(
            TenantQuota(
                tenant_id=tenant.id,
                resource=QUOTA_UPLINKS_PER_DAY,
                limit=2,
            )
        )
        session.commit()
        assert (
            check_plan_limit(
                session,
                tenant.id,
                QUOTA_UPLINKS_PER_DAY,
                delta=1,
            )
            is None
        )
        metering.record_usage(
            tenant_id=tenant.id,
            app_id=application.id,
            metric=USAGE_UPLINKS,
            delta=2,
            event_id="direct:1",
        )
        with pytest.raises(PlanLimitError) as exc:
            check_plan_limit(
                session,
                tenant.id,
                QUOTA_UPLINKS_PER_DAY,
                delta=1,
            )
        assert exc.value.status_code == 429
        assert exc.value.body["code"] == "plan_limit_exceeded"
    with SessionLocal() as session:
        persisted = session.get(Tenant, tenant.id)
        if persisted is not None:
            session.delete(persisted)
            session.commit()


def test_asyncio_storage_collector_snapshot_noop_run():
    collector = metering.StorageGaugeCollector(lambda: [])
    assert collector.snapshot_once() == 0

    async def _run():
        stop = asyncio.Event()
        stop.set()
        await collector.run_forever(stop)

    asyncio.run(_run())
