import json
import logging
from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import grpc
import jwt
import pytest
from fastapi.testclient import TestClient
from linx_shared.auth import ACCESS_TOKEN_AUDIENCE, JWT_ISSUER
from linx_shared.clients.docker_provisioner import ProvisionerClientError
from linx_shared.core.exceptions import ExternalServiceError
from linx_shared.core.rabbitmq import tenant_user
from linx_shared.models.api_credential import ApiCredential
from linx_shared.models.api_request_log import ApiRequestLog
from linx_shared.models.application import Application
from linx_shared.models.application_instance import ApplicationInstance
from linx_shared.models.board_integration import BoardIntegration
from linx_shared.models.device import Device
from linx_shared.models.job import Job
from linx_shared.models.job_outbox import JobOutbox
from linx_shared.models.network_connection import NetworkConnection
from linx_shared.models.telemetry_field import TelemetryField
from linx_shared.models.tenant import Tenant
from linx_shared.models.tenant_user import TenantUser
from linx_shared.models.user import User
from linx_shared.models.webhook_delivery import WebhookDelivery
from linx_shared.models.webhook_endpoint import WebhookEndpoint
from sqlalchemy import event, func, select
from sqlalchemy.exc import SQLAlchemyError

from control_api.dependencies import get_chirpstack_client
from control_api.jobs import create_provisioning_job
from control_api.main import app
from control_api.models import (
    Alert,
    DownlinkQueue,
    NotificationContact,
    Rule,
    RuleDeletion,
)
from control_api.services import tenant_teardown as teardown_service
from control_api.services.tenant_teardown import TenantCascadeError
from tests.fakes import FakeChirpStackClient

SERVICE_TOKEN = "test-service-token-0123456789abcdef"
client = TestClient(app, headers={"X-Service-Token": SERVICE_TOKEN})
anonymous_client = TestClient(app)


class _NotFound(grpc.RpcError):
    def code(self):
        return grpc.StatusCode.NOT_FOUND

    def details(self) -> str:
        return "not found"


def _jwt_headers(
    private_key: str, tenant_id, actor_id=None, permissions=None
) -> dict[str, str]:
    now = datetime.now(timezone.utc)
    claims = {
        "sub": str(actor_id or uuid4()),
        "type": "access",
        "is_admin": False,
        "permissions": (
            [f"tenant:{tenant_id}:admin"]
            if permissions is None
            else permissions
        ),
        "iss": JWT_ISSUER,
        "aud": ACCESS_TOKEN_AUDIENCE,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=5)).timestamp()),
    }
    token = jwt.encode(claims, private_key, algorithm="RS256")
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture(autouse=True)
def chirpstack() -> Generator[FakeChirpStackClient, None, None]:
    fake = FakeChirpStackClient()

    def override() -> FakeChirpStackClient:
        return fake

    app.dependency_overrides[get_chirpstack_client] = override
    yield fake
    app.dependency_overrides.pop(get_chirpstack_client, None)


@pytest.fixture(autouse=True)
def _db_context(db_session):
    yield


def _create_tenant(db_session, name: str = "Tenant Teardown") -> Tenant:
    tenant = Tenant(name=name, description="")
    db_session.add(tenant)
    db_session.commit()
    db_session.refresh(tenant)
    return tenant


def _create_app(
    db_session, tenant: Tenant, name: str = "App Teardown"
) -> Application:
    application = Application(tenant_id=tenant.id, name=name, description="")
    db_session.add(application)
    db_session.commit()
    db_session.refresh(application)
    return application


def _ordered_apps(db_session, tenant: Tenant) -> list[Application]:
    return list(
        db_session.scalars(
            select(Application)
            .where(Application.tenant_id == tenant.id)
            .order_by(Application.created_at, Application.id)
        ).all()
    )


def _audit_events(caplog) -> list[dict]:
    events = []
    for record in caplog.records:
        if record.name != "control_api.services.tenant_teardown":
            continue
        try:
            payload = json.loads(record.getMessage())
        except ValueError:
            continue
        if "event" in payload:
            events.append(payload)
    return events


def _fail_method_for_arg(
    monkeypatch, fake, method_name: str, fail_arg: str, exc: Exception
):
    original = getattr(fake, method_name)

    def wrapper(arg, *args, **kwargs):
        if str(arg) == fail_arg:
            raise exc
        return original(arg, *args, **kwargs)

    monkeypatch.setattr(fake, method_name, wrapper)

    def restore() -> None:
        monkeypatch.setattr(fake, method_name, original)

    return restore


def test_delete_tenant_teardown_two_apps_order_cascade_and_audit(
    db_session,
    chirpstack,
    rabbitmq,
    docker_provisioner,
    mqtt_admin,
    jwt_private_key,
    monkeypatch,
    caplog,
):
    caplog.set_level(
        logging.INFO, logger="control_api.services.tenant_teardown"
    )
    tenant = _create_tenant(db_session)
    app_one = _create_app(db_session, tenant, "App Um")
    app_two = _create_app(db_session, tenant, "App Dois")
    apps = _ordered_apps(db_session, tenant)
    assert {app.id for app in apps} == {app_one.id, app_two.id}

    order: list[tuple[str, str]] = []

    def record(fake, method_name, label):
        original = getattr(fake, method_name)

        def wrapper(arg, *args, **kwargs):
            order.append((label, str(arg)))
            return original(arg, *args, **kwargs)

        monkeypatch.setattr(fake, method_name, wrapper)

    record(docker_provisioner, "deprovision", "provisioner")
    record(chirpstack, "delete_application", "chirpstack_application")
    record(rabbitmq, "delete_user", "rabbitmq")
    record(mqtt_admin, "delete_tenant", "mosquitto")
    record(chirpstack, "delete_tenant", "chirpstack_tenant")

    actor_id = uuid4()
    headers = {
        **_jwt_headers(jwt_private_key, tenant.id, actor_id=actor_id),
        "X-Request-ID": "req-442-success",
    }
    response = anonymous_client.delete(
        f"/api/v1/tenant/{tenant.id}", headers=headers
    )

    assert response.status_code == 204
    expected = []
    for application in apps:
        app_key = str(application.id)
        expected.extend(
            [
                ("provisioner", app_key),
                ("chirpstack_application", app_key),
                ("rabbitmq", tenant_user(app_key)),
                ("mosquitto", app_key),
            ]
        )
    expected.append(("chirpstack_tenant", str(tenant.id)))
    assert order == expected

    assert mqtt_admin.deleted == [str(app.id) for app in apps]
    assert rabbitmq.deleted_users == [tenant_user(str(app.id)) for app in apps]

    db_session.expire_all()
    assert db_session.get(Tenant, tenant.id) is None
    assert (
        db_session.scalars(
            select(Application).where(Application.tenant_id == tenant.id)
        ).all()
        == []
    )

    events = _audit_events(caplog)
    succeeded = [
        item for item in events if item["event"] == "tenant.teardown.succeeded"
    ]
    assert len(succeeded) == 1
    payload = succeeded[0]
    assert payload["tenant_id"] == str(tenant.id)
    assert payload["actor_sub"] == str(actor_id)
    assert payload["request_id"] == "req-442-success"
    assert payload["apps"] == [str(app.id) for app in apps]


@pytest.mark.parametrize(
    "dependency",
    ["provisioner", "chirpstack_application", "rabbitmq", "mosquitto"],
)
def test_delete_tenant_partial_failure_keeps_rows_and_retry_succeeds(
    dependency,
    db_session,
    chirpstack,
    rabbitmq,
    docker_provisioner,
    mqtt_admin,
    monkeypatch,
    caplog,
):
    caplog.set_level(
        logging.INFO, logger="control_api.services.tenant_teardown"
    )
    tenant = _create_tenant(db_session)
    _create_app(db_session, tenant, "App Um")
    _create_app(db_session, tenant, "App Dois")
    apps = _ordered_apps(db_session, tenant)
    second_id = str(apps[1].id)

    if dependency == "provisioner":
        restore = _fail_method_for_arg(
            monkeypatch,
            docker_provisioner,
            "deprovision",
            second_id,
            ProvisionerClientError("Provisioner error: boom", status_code=502),
        )
        expected_detail = (
            "Failed to deprovision application: Provisioner error: boom"
        )
    elif dependency == "chirpstack_application":
        restore = _fail_method_for_arg(
            monkeypatch,
            chirpstack,
            "delete_application",
            second_id,
            ExternalServiceError("chirpstack", "delete_application", "boom"),
        )
        expected_detail = "Failed to delete application in ChirpStack: boom"
    elif dependency == "rabbitmq":
        restore = _fail_method_for_arg(
            monkeypatch,
            rabbitmq,
            "delete_user",
            tenant_user(second_id),
            ExternalServiceError("rabbitmq", "delete_user", "boom"),
        )
        expected_detail = (
            f"Failed to delete RabbitMQ user for application "
            f"{second_id}: boom"
        )
    else:
        restore = _fail_method_for_arg(
            monkeypatch,
            mqtt_admin,
            "delete_tenant",
            second_id,
            ExternalServiceError("mosquitto", "delete_tenant", "boom"),
        )
        expected_detail = (
            f"Failed to delete MQTT tenant for application {second_id}: boom"
        )

    response = client.delete(f"/api/v1/tenant/{tenant.id}")

    assert response.status_code == 502
    assert response.json() == {"detail": expected_detail}
    db_session.expire_all()
    assert db_session.get(Tenant, tenant.id) is not None
    assert {
        item.id
        for item in db_session.scalars(
            select(Application).where(Application.tenant_id == tenant.id)
        ).all()
    } == {app.id for app in apps}
    assert chirpstack.deleted_tenants == []

    events = _audit_events(caplog)
    failed = [
        item for item in events if item["event"] == "tenant.teardown.failed"
    ]
    assert len(failed) == 1
    assert failed[0]["failed_dependency"] == dependency
    assert failed[0]["failed_app_id"] == second_id
    assert failed[0]["apps"] == [str(app.id) for app in apps]
    assert failed[0]["tenant_id"] == str(tenant.id)
    assert not any(
        item["event"] == "tenant.teardown.succeeded" for item in events
    )

    restore()
    retry = client.delete(f"/api/v1/tenant/{tenant.id}")

    assert retry.status_code == 204
    assert set(mqtt_admin.deleted) == {str(app.id) for app in apps}
    assert set(rabbitmq.deleted_users) == {
        tenant_user(str(app.id)) for app in apps
    }
    assert set(docker_provisioner.deprovisioned) == {
        str(app.id) for app in apps
    }
    assert set(chirpstack.deleted_applications) == {
        str(app.id) for app in apps
    }
    assert chirpstack.deleted_tenants == [str(tenant.id)]
    db_session.expire_all()
    assert db_session.get(Tenant, tenant.id) is None


def test_delete_tenant_chirpstack_tenant_failure_then_retry(
    db_session, chirpstack, monkeypatch, caplog
):
    caplog.set_level(
        logging.INFO, logger="control_api.services.tenant_teardown"
    )
    tenant = _create_tenant(db_session)
    _create_app(db_session, tenant, "App Um")
    _create_app(db_session, tenant, "App Dois")
    apps = _ordered_apps(db_session, tenant)
    restore = _fail_method_for_arg(
        monkeypatch,
        chirpstack,
        "delete_tenant",
        str(tenant.id),
        ExternalServiceError("chirpstack", "delete_tenant", "boom"),
    )

    response = client.delete(f"/api/v1/tenant/{tenant.id}")

    assert response.status_code == 502
    assert response.json() == {
        "detail": "Failed to delete tenant in ChirpStack: boom"
    }
    db_session.expire_all()
    assert db_session.get(Tenant, tenant.id) is not None
    assert len(_ordered_apps(db_session, tenant)) == 2
    failed = [
        item
        for item in _audit_events(caplog)
        if item["event"] == "tenant.teardown.failed"
    ]
    assert failed[-1]["failed_dependency"] == "chirpstack_tenant"
    assert failed[-1]["failed_app_id"] is None
    assert failed[-1]["apps"] == [str(app.id) for app in apps]

    restore()
    retry = client.delete(f"/api/v1/tenant/{tenant.id}")

    assert retry.status_code == 204
    assert chirpstack.deleted_tenants[-1] == str(tenant.id)
    db_session.expire_all()
    assert db_session.get(Tenant, tenant.id) is None


def test_delete_tenant_tolerates_not_found_provisioner_and_chirpstack(
    db_session, chirpstack, docker_provisioner, caplog
):
    caplog.set_level(
        logging.INFO, logger="control_api.services.tenant_teardown"
    )
    tenant = _create_tenant(db_session)
    _create_app(db_session, tenant, "App Um")
    docker_provisioner.error = ProvisionerClientError(
        "Provisioner error: not found",
        status_code=502,
        grpc_code=grpc.StatusCode.NOT_FOUND,
    )
    chirpstack.application_error = ExternalServiceError(
        "chirpstack",
        "delete_application",
        "not found",
        original_error=_NotFound(),
    )
    chirpstack.tenant_error = ExternalServiceError(
        "chirpstack",
        "delete_tenant",
        "not found",
        original_error=_NotFound(),
    )

    response = client.delete(f"/api/v1/tenant/{tenant.id}")

    assert response.status_code == 204
    assert any(
        item["event"] == "tenant.teardown.succeeded"
        for item in _audit_events(caplog)
    )
    db_session.expire_all()
    assert db_session.get(Tenant, tenant.id) is None


def test_delete_tenant_maps_provisioner_status_code(
    db_session, docker_provisioner, caplog
):
    caplog.set_level(
        logging.INFO, logger="control_api.services.tenant_teardown"
    )
    tenant = _create_tenant(db_session)
    _create_app(db_session, tenant, "App Um")
    docker_provisioner.error = ProvisionerClientError(
        "Provisioner error: unavailable",
        status_code=503,
        grpc_code=grpc.StatusCode.UNAVAILABLE,
    )

    response = client.delete(f"/api/v1/tenant/{tenant.id}")

    assert response.status_code == 503
    assert response.json() == {
        "detail": "Failed to deprovision application: "
        "Provisioner error: unavailable"
    }
    db_session.expire_all()
    assert db_session.get(Tenant, tenant.id) is not None


def test_delete_tenant_without_provisioner_continues(db_session, caplog):
    caplog.set_level(
        logging.WARNING, logger="control_api.services.tenant_teardown"
    )
    from control_api.dependencies import get_docker_provisioner_client

    tenant = _create_tenant(db_session)
    _create_app(db_session, tenant, "App Um")
    previous = app.dependency_overrides.get(get_docker_provisioner_client)
    app.dependency_overrides[get_docker_provisioner_client] = lambda: None
    try:
        response = client.delete(f"/api/v1/tenant/{tenant.id}")
    finally:
        if previous is None:
            app.dependency_overrides.pop(get_docker_provisioner_client, None)
        else:
            app.dependency_overrides[get_docker_provisioner_client] = previous

    assert response.status_code == 204
    assert "PROVISIONER_GRPC_HOST is not configured" in caplog.text


def test_delete_tenant_with_active_provisioning_job_returns_409(
    db_session, chirpstack, rabbitmq, docker_provisioner, mqtt_admin, caplog
):
    caplog.set_level(
        logging.INFO, logger="control_api.services.tenant_teardown"
    )
    tenant = _create_tenant(db_session)
    _create_app(db_session, tenant, "App Um")
    second = _create_app(db_session, tenant, "App Dois")
    apps = _ordered_apps(db_session, tenant)
    create_provisioning_job(db_session, tenant.id, second.id)

    response = client.delete(
        f"/api/v1/tenant/{tenant.id}",
        headers={"X-Request-ID": "req-442-blocked"},
    )

    assert response.status_code == 409
    assert response.json() == {
        "detail": "Application provisioning is in progress; retry later."
    }
    assert docker_provisioner.deprovisioned == []
    assert chirpstack.deleted_applications == []
    assert rabbitmq.deleted_users == []
    assert mqtt_admin.deleted == []
    assert chirpstack.deleted_tenants == []
    db_session.expire_all()
    assert db_session.get(Tenant, tenant.id) is not None
    assert len(_ordered_apps(db_session, tenant)) == 2
    blocked = [
        item
        for item in _audit_events(caplog)
        if item["event"] == "tenant.teardown.blocked"
    ]
    assert len(blocked) == 1
    assert blocked[0]["failed_dependency"] == "active_provisioning_job"
    assert blocked[0]["failed_app_id"] == str(second.id)
    assert blocked[0]["apps"] == [str(app.id) for app in apps]
    assert blocked[0]["request_id"] == "req-442-blocked"


def test_delete_tenant_uses_for_update_locks(db_session):
    from linx_shared.db.base import engine

    tenant = _create_tenant(db_session)
    _create_app(db_session, tenant, "App Um")
    statements: list[str] = []

    def listener(conn, cursor, statement, parameters, context, executemany):
        statements.append(" ".join(statement.upper().split()))

    event.listen(engine, "before_cursor_execute", listener)
    try:
        response = client.delete(f"/api/v1/tenant/{tenant.id}")
    finally:
        event.remove(engine, "before_cursor_execute", listener)

    assert response.status_code == 204
    tenant_locks = [
        item
        for item in statements
        if "FROM TENANT" in item and "FOR UPDATE" in item
    ]
    app_locks = [
        item
        for item in statements
        if "FROM APPLICATION" in item and "FOR UPDATE" in item
    ]
    assert tenant_locks, statements
    assert app_locks, statements
    assert statements.index(tenant_locks[0]) < statements.index(app_locks[0])


def test_delete_tenant_commit_failure_rolls_back_logs_and_retry_succeeds(
    db_session, chirpstack, docker_provisioner, mqtt_admin, rabbitmq, caplog
):
    caplog.set_level(
        logging.INFO, logger="control_api.services.tenant_teardown"
    )
    tenant = _create_tenant(db_session)
    _create_app(db_session, tenant, "App Um")
    _create_app(db_session, tenant, "App Dois")
    apps = _ordered_apps(db_session, tenant)

    def fail_commit(session):
        raise SQLAlchemyError("commit boom")

    event.listen(db_session, "before_commit", fail_commit)
    try:
        response = client.delete(f"/api/v1/tenant/{tenant.id}")
    finally:
        event.remove(db_session, "before_commit", fail_commit)

    assert response.status_code == 500
    assert response.json() == {"detail": "Failed to delete tenant!"}
    db_session.expire_all()
    assert db_session.get(Tenant, tenant.id) is not None
    assert {app.id for app in _ordered_apps(db_session, tenant)} == {
        app.id for app in apps
    }
    events = _audit_events(caplog)
    assert not any(
        item["event"] == "tenant.teardown.succeeded" for item in events
    )
    failed = [
        item for item in events if item["event"] == "tenant.teardown.failed"
    ]
    assert failed[-1]["failed_dependency"] == "database"
    assert "commit boom" in failed[-1]["error"]

    retry = client.delete(f"/api/v1/tenant/{tenant.id}")

    assert retry.status_code == 204
    db_session.expire_all()
    assert db_session.get(Tenant, tenant.id) is None


def test_delete_tenant_cascade_failure_rolls_back_and_retry_succeeds(
    db_session, chirpstack, monkeypatch, caplog
):
    caplog.set_level(
        logging.INFO, logger="control_api.services.tenant_teardown"
    )
    tenant = _create_tenant(db_session)
    _create_app(db_session, tenant, "App Um")
    original = teardown_service._ensure_cascade_complete

    def fail_cascade(db, tenant_id, app_ids):
        raise TenantCascadeError("cascade boom")

    monkeypatch.setattr(
        teardown_service, "_ensure_cascade_complete", fail_cascade
    )
    response = client.delete(f"/api/v1/tenant/{tenant.id}")

    assert response.status_code == 500
    assert response.json() == {"detail": "Failed to delete tenant!"}
    db_session.expire_all()
    assert db_session.get(Tenant, tenant.id) is not None
    assert len(_ordered_apps(db_session, tenant)) == 1
    failed = [
        item
        for item in _audit_events(caplog)
        if item["event"] == "tenant.teardown.failed"
    ]
    assert failed[-1]["failed_dependency"] == "database"
    assert failed[-1]["error"] == "cascade boom"
    assert failed[-1]["error_type"] == "TenantCascadeError"

    monkeypatch.setattr(teardown_service, "_ensure_cascade_complete", original)
    retry = client.delete(f"/api/v1/tenant/{tenant.id}")

    assert retry.status_code == 204
    db_session.expire_all()
    assert db_session.get(Tenant, tenant.id) is None


def test_delete_tenant_cascades_all_fk_children_and_preserves_log(
    db_session, chirpstack
):
    tenant = _create_tenant(db_session)
    app = _create_app(db_session, tenant, "App Cascata")
    user = User(email=f"cascade-{uuid4()}@example.com", password_hash="x")
    db_session.add(user)
    db_session.flush()
    db_session.add(TenantUser(tenant_id=tenant.id, user_id=user.id))

    instance = ApplicationInstance(app_id=app.id, status="running")
    network = NetworkConnection(
        tenant_id=tenant.id,
        app_id=app.id,
        name="conn",
        provider_type="chirpstack",
        ingest_token_hash=uuid4().bytes,
    )
    db_session.add_all([instance, network])
    db_session.flush()

    device = Device(
        dev_eui=uuid4().hex[:16],
        app_id=app.id,
        device_profile_id=uuid4(),
        join_eui=uuid4().hex[:16],
        app_key=b"secret",
        network_connection_id=network.id,
    )
    db_session.add(device)
    db_session.flush()
    db_session.add(TelemetryField(device_id=device.id, field_name="temp"))

    credential = ApiCredential(
        application_id=app.id,
        name="cred",
        key_prefix=uuid4().hex[:12],
        key_hash=b"hash",
        scopes=[],
    )
    db_session.add(credential)
    db_session.flush()
    db_session.add(
        ApiRequestLog(
            credential_id=credential.id,
            application_id=app.id,
            method="GET",
            path="/api/v1/ext/v1/apps",
            status_code=200,
            latency_ms=1,
        )
    )
    endpoint = WebhookEndpoint(
        application_id=app.id,
        credential_id=credential.id,
        url="https://example.com/hook",
        secret=b"secret",
        events=["up"],
    )
    db_session.add(endpoint)
    db_session.flush()
    db_session.add(
        WebhookDelivery(
            webhook_id=endpoint.id,
            application_id=app.id,
            event_id=uuid4(),
            event_type="up",
            status="pending",
        )
    )
    db_session.add(
        BoardIntegration(application_id=app.id, kind="thingsboard", config={})
    )
    db_session.add(
        NotificationContact(
            tenant_id=tenant.id,
            application_id=app.id,
            channel="email",
            value="ops@example.com",
        )
    )
    rule = Rule(
        tenant_id=tenant.id,
        application_id=app.id,
        sensor_field="temp",
        operator=">",
        threshold=10.0,
        action_type="email",
    )
    db_session.add(rule)
    db_session.flush()
    db_session.add(
        Alert(
            rule_id=rule.id,
            dev_eui=device.dev_eui,
            triggered_at=datetime.now(timezone.utc),
            message="alerta",
        )
    )
    db_session.add(
        RuleDeletion(
            rule_id=rule.id,
            tenant_id=tenant.id,
            application_id=app.id,
        )
    )
    db_session.add(
        DownlinkQueue(
            tenant_id=tenant.id,
            application_id=app.id,
            network_connection_id=network.id,
            dev_eui=device.dev_eui,
            payload=b"x",
            f_port=1,
            scheduled_at=datetime.now(timezone.utc),
        )
    )
    job = Job(
        type="test",
        tenant_id=tenant.id,
        subject_id=app.id,
        status="succeeded",
        payload={},
        command_exchange="x",
        command_routing_key="y",
        deduplication_key=f"test:{uuid4()}",
    )
    db_session.add(job)
    db_session.flush()
    db_session.add(
        JobOutbox(
            job_id=job.id,
            exchange="x",
            routing_key="y",
            payload={},
        )
    )
    db_session.commit()
    tenant_id = tenant.id
    app_id = app.id
    device_id = device.id
    rule_id = rule.id
    job_id = job.id
    request_log_id = db_session.scalar(
        select(ApiRequestLog.id).where(ApiRequestLog.application_id == app_id)
    )

    response = client.delete(f"/api/v1/tenant/{tenant_id}")

    assert response.status_code == 204
    db_session.expire_all()
    for model, predicate in (
        (Tenant, Tenant.id == tenant_id),
        (Application, Application.tenant_id == tenant_id),
        (TenantUser, TenantUser.tenant_id == tenant_id),
        (ApplicationInstance, ApplicationInstance.app_id == app_id),
        (NetworkConnection, NetworkConnection.tenant_id == tenant_id),
        (Device, Device.app_id == app_id),
        (TelemetryField, TelemetryField.device_id == device_id),
        (ApiCredential, ApiCredential.application_id == app_id),
        (WebhookEndpoint, WebhookEndpoint.application_id == app_id),
        (WebhookDelivery, WebhookDelivery.application_id == app_id),
        (BoardIntegration, BoardIntegration.application_id == app_id),
        (NotificationContact, NotificationContact.tenant_id == tenant_id),
        (Rule, Rule.tenant_id == tenant_id),
        (Alert, Alert.rule_id == rule_id),
        (RuleDeletion, RuleDeletion.tenant_id == tenant_id),
        (DownlinkQueue, DownlinkQueue.tenant_id == tenant_id),
        (Job, Job.tenant_id == tenant_id),
        (JobOutbox, JobOutbox.job_id == job_id),
    ):
        count = db_session.scalar(
            select(func.count()).select_from(model).where(predicate)
        )
        assert count == 0, model.__name__
    preserved = db_session.get(ApiRequestLog, request_log_id)
    assert preserved is not None
    assert preserved.application_id is None
    assert preserved.credential_id is None


def test_delete_tenant_rbac_and_not_found(db_session, jwt_private_key):
    tenant = _create_tenant(db_session)
    _create_app(db_session, tenant, "App RBAC")
    other_tenant = _create_tenant(db_session, "Outro")
    read_only = anonymous_client.delete(
        f"/api/v1/tenant/{tenant.id}",
        headers=_jwt_headers(
            jwt_private_key,
            tenant.id,
            permissions=[f"tenant:{tenant.id}:read"],
        ),
    )
    other = anonymous_client.delete(
        f"/api/v1/tenant/{tenant.id}",
        headers=_jwt_headers(
            jwt_private_key,
            other_tenant.id,
            permissions=[f"tenant:{other_tenant.id}:admin"],
        ),
    )
    unauthenticated = anonymous_client.delete(f"/api/v1/tenant/{tenant.id}")
    fake_id = uuid4()
    not_found = client.delete(f"/api/v1/tenant/{fake_id}")

    assert read_only.status_code == 403
    assert other.status_code == 403
    assert unauthenticated.status_code == 401
    assert not_found.status_code == 404
    assert not_found.json() == {"detail": "Tenant not found!"}
    db_session.expire_all()
    assert db_session.get(Tenant, tenant.id) is not None


def test_delete_tenant_redis_unavailable_aborts_before_external_calls(
    db_session,
    chirpstack,
    rabbitmq,
    docker_provisioner,
    mqtt_admin,
    monkeypatch,
):
    import redis

    tenant = _create_tenant(db_session)
    _create_app(db_session, tenant, "App Redis Down")
    user = User(email=f"redis-down-{uuid4()}@example.com", password_hash="x")
    db_session.add(user)
    db_session.flush()
    db_session.add(TenantUser(tenant_id=tenant.id, user_id=user.id))
    db_session.commit()

    class _BrokenRedis:
        def get(self, *args, **kwargs):
            raise redis.ConnectionError("redis down")

        def exists(self, *args, **kwargs):
            raise redis.ConnectionError("redis down")

        def incr(self, *args, **kwargs):
            raise redis.ConnectionError("redis down")

        def set(self, *args, **kwargs):
            raise redis.ConnectionError("redis down")

    monkeypatch.setattr(
        teardown_service.redis_client,
        "get_auth_redis",
        lambda: _BrokenRedis(),
    )
    response = client.delete(f"/api/v1/tenant/{tenant.id}")

    assert response.status_code == 503
    assert response.json() == {"detail": "auth.version_unavailable"}
    assert docker_provisioner.deprovisioned == []
    assert chirpstack.deleted_applications == []
    assert chirpstack.deleted_tenants == []
    assert rabbitmq.deleted_users == []
    assert mqtt_admin.deleted == []
    db_session.expire_all()
    assert db_session.get(Tenant, tenant.id) is not None


def test_delete_tenant_commit_failure_restores_tenant_version(
    db_session, chirpstack, docker_provisioner, mqtt_admin, rabbitmq
):
    from control_api.redis_client import get_auth_redis

    tenant = _create_tenant(db_session)
    _create_app(db_session, tenant, "App Rollback Bump")
    user = User(
        email=f"rollback-bump-{uuid4()}@example.com", password_hash="x"
    )
    db_session.add(user)
    db_session.flush()
    db_session.add(TenantUser(tenant_id=tenant.id, user_id=user.id))
    db_session.commit()
    key = f"auth:tenant_ver:{user.id}:{tenant.id}"
    auth_redis = get_auth_redis()
    auth_redis.setex(key, 60, "2")

    def fail_commit(session):
        raise SQLAlchemyError("commit boom")

    event.listen(db_session, "before_commit", fail_commit)
    try:
        response = client.delete(f"/api/v1/tenant/{tenant.id}")
    finally:
        event.remove(db_session, "before_commit", fail_commit)

    assert response.status_code == 500
    assert response.json() == {"detail": "Failed to delete tenant!"}
    assert auth_redis.get(key) == "2"
    db_session.expire_all()
    assert db_session.get(Tenant, tenant.id) is not None
    auth_redis.delete(key)
