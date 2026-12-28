"""Testes de quotas por tenant (#444)."""

import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import jwt
import pytest
import redis
from chirpstack_api import api
from fastapi.testclient import TestClient
from linx_shared.auth import ACCESS_TOKEN_AUDIENCE, JWT_ISSUER
from linx_shared.models.application import Application
from linx_shared.models.application_instance import ApplicationInstance
from linx_shared.models.device import Device
from linx_shared.models.tenant import Tenant
from linx_shared.models.tenant_quota import (
    QUOTA_APPLICATIONS,
    QUOTA_CONTAINERS,
    QUOTA_DEVICES,
    QUOTA_GATEWAYS,
    TenantQuota,
)
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from control_api.config import settings
from control_api.dependencies import get_chirpstack_client
from control_api.main import app
from control_api.services.quota import (
    QuotaError,
    count_resource,
    enforce_tenant_quota,
    resolve_limit,
)
from tests.fakes import FakeChirpStackClient

SERVICE_TOKEN = "test-service-token-0123456789abcdef"
client = TestClient(app, headers={"X-Service-Token": SERVICE_TOKEN})
PROFILE_ID = "11111111-1111-4111-8111-111111111111"


@pytest.fixture(autouse=True)
def chirpstack(monkeypatch):
    fake = FakeChirpStackClient()
    fake.profiles = [api.DeviceProfileListItem(id=PROFILE_ID, name="perfil")]
    app.dependency_overrides[get_chirpstack_client] = lambda: fake
    yield fake
    app.dependency_overrides.pop(get_chirpstack_client, None)


def _create_tenant(db: Session, **kwargs) -> Tenant:
    tenant = Tenant(name=f"tenant-{uuid.uuid4().hex[:8]}", **kwargs)
    db.add(tenant)
    db.commit()
    db.refresh(tenant)
    return tenant


def _set_quota(db: Session, tenant_id, resource: str, limit: int) -> None:
    db.add(TenantQuota(tenant_id=tenant_id, resource=resource, limit=limit))
    db.commit()


def _app_payload(name: str = "App") -> dict:
    return {"name": name}


def _device_payload(app_id: str) -> dict:
    return {
        "dev_eui": uuid.uuid4().hex[:16],
        "app_id": app_id,
        "join_eui": "0011223344556677",
        "app_key": "00112233445566778899aabbccddeeff",
        "device_profile_id": PROFILE_ID,
    }


def _jwt_headers(private_key: str, tenant_id, permissions: list[str]):
    now = datetime.now(timezone.utc)
    token = jwt.encode(
        {
            "sub": str(uuid.uuid4()),
            "type": "access",
            "is_admin": False,
            "permissions": permissions,
            "iss": JWT_ISSUER,
            "aud": ACCESS_TOKEN_AUDIENCE,
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=5)).timestamp()),
        },
        private_key,
        algorithm="RS256",
    )
    return {"Authorization": f"Bearer {token}"}


def _assert_fixed_error(response, status_code, code, resource, limit, current):
    assert response.status_code == status_code
    assert response.json() == {
        "code": code,
        "resource": resource,
        "limit": limit,
        "current": current,
    }
    assert "Retry-After" not in response.headers


@pytest.mark.parametrize(
    "row_limit, legacy, expected",
    [
        (None, 0, ("unlimited", None)),
        (None, 2, ("numeric", 2)),
        (None, 5, ("numeric", 5)),
        (0, 0, ("blocked", 0)),
        (0, 3, ("blocked", 0)),
        (4, 0, ("numeric", 4)),
        (4, 2, ("numeric", 4)),
    ],
)
@pytest.mark.parametrize("resource", [QUOTA_DEVICES, QUOTA_GATEWAYS])
def test_device_gateway_precedence_matrix(
    db_session, resource, row_limit, legacy, expected
):
    legacy_field = (
        "max_device_count"
        if resource == QUOTA_DEVICES
        else "max_gateway_count"
    )
    tenant = _create_tenant(
        db_session,
        can_have_gateways=True,
        **{legacy_field: legacy},
    )
    if row_limit is not None:
        _set_quota(db_session, tenant.id, resource, row_limit)

    resolved = resolve_limit(db_session, tenant, resource)
    mode, value = expected
    if mode == "unlimited":
        assert resolved.unlimited is True
    elif mode == "blocked":
        assert resolved.blocked is True
    else:
        assert resolved.unlimited is False
        assert resolved.blocked is False
        assert resolved.limit == value


def test_legacy_zero_is_unlimited_but_explicit_quota_zero_blocks(
    db_session,
):
    tenant = _create_tenant(
        db_session, max_device_count=0, can_have_gateways=True
    )
    assert resolve_limit(db_session, tenant, QUOTA_DEVICES).unlimited
    assert resolve_limit(db_session, tenant, QUOTA_GATEWAYS).unlimited

    _set_quota(db_session, tenant.id, QUOTA_DEVICES, 0)
    with pytest.raises(QuotaError) as exc:
        enforce_tenant_quota(db_session, tenant.id, QUOTA_DEVICES)
    assert exc.value.status_code == 403
    assert exc.value.body == {
        "code": "feature_disabled",
        "resource": "devices",
        "limit": 0,
        "current": 0,
    }


def test_gateway_flag_disabled_returns_403_even_with_override(db_session):
    tenant = _create_tenant(
        db_session, can_have_gateways=False, max_gateway_count=5
    )
    _set_quota(db_session, tenant.id, QUOTA_GATEWAYS, 3)
    with pytest.raises(QuotaError) as exc:
        enforce_tenant_quota(db_session, tenant.id, QUOTA_GATEWAYS)
    assert exc.value.status_code == 403
    assert exc.value.body["code"] == "feature_disabled"
    assert exc.value.body["resource"] == "gateways"


def test_application_create_exceeded_returns_429_fixed_body_without_retry(
    db_session,
):
    tenant = _create_tenant(db_session)
    _set_quota(db_session, tenant.id, QUOTA_APPLICATIONS, 1)
    first = client.post(
        f"/api/v1/tenant/{tenant.id}/applications",
        json=_app_payload("A"),
    )
    assert first.status_code == 201

    second = client.post(
        f"/api/v1/tenant/{tenant.id}/applications",
        json=_app_payload("B"),
    )
    _assert_fixed_error(second, 429, "quota_exceeded", "applications", 1, 1)
    assert (
        db_session.scalar(
            select(func.count())
            .select_from(Application)
            .where(Application.tenant_id == tenant.id)
        )
        == 1
    )


def test_application_create_explicit_zero_returns_403(db_session):
    tenant = _create_tenant(db_session)
    _set_quota(db_session, tenant.id, QUOTA_APPLICATIONS, 0)
    response = client.post(
        f"/api/v1/tenant/{tenant.id}/applications",
        json=_app_payload(),
    )
    _assert_fixed_error(
        response, 403, "feature_disabled", "applications", 0, 0
    )


def test_containers_quota_blocks_application_instance_creation(db_session):
    tenant = _create_tenant(db_session)
    _set_quota(db_session, tenant.id, QUOTA_CONTAINERS, 1)
    assert (
        client.post(
            f"/api/v1/tenant/{tenant.id}/applications",
            json=_app_payload("A"),
        ).status_code
        == 201
    )
    second = client.post(
        f"/api/v1/tenant/{tenant.id}/applications",
        json=_app_payload("B"),
    )
    _assert_fixed_error(second, 429, "quota_exceeded", "containers", 1, 1)
    assert (
        db_session.scalar(
            select(func.count())
            .select_from(ApplicationInstance)
            .join(Application, ApplicationInstance.app_id == Application.id)
            .where(Application.tenant_id == tenant.id)
        )
        == 1
    )


def test_device_create_quota_429_and_explicit_zero_403(db_session):
    tenant = _create_tenant(db_session, max_device_count=1)
    app_row = Application(tenant_id=tenant.id, name="App")
    db_session.add(app_row)
    db_session.commit()
    assert (
        client.post(
            "/api/v1/devices", json=_device_payload(str(app_row.id))
        ).status_code
        == 201
    )

    second = client.post(
        "/api/v1/devices", json=_device_payload(str(app_row.id))
    )
    _assert_fixed_error(second, 429, "quota_exceeded", "devices", 1, 1)

    tenant2 = _create_tenant(db_session)
    app2 = Application(tenant_id=tenant2.id, name="App2")
    db_session.add(app2)
    db_session.commit()
    _set_quota(db_session, tenant2.id, QUOTA_DEVICES, 0)
    blocked = client.post(
        "/api/v1/devices", json=_device_payload(str(app2.id))
    )
    _assert_fixed_error(blocked, 403, "feature_disabled", "devices", 0, 0)


def test_grandfathering_allows_read_update_delete_but_not_new(
    db_session, jwt_private_key
):
    tenant = _create_tenant(db_session, max_device_count=1)
    app_row = Application(tenant_id=tenant.id, name="App")
    db_session.add(app_row)
    db_session.commit()
    devices = [
        Device(
            dev_eui=f"{index:016x}",
            app_id=app_row.id,
            device_profile_id=uuid.UUID(PROFILE_ID),
            join_eui="0011223344556677",
            app_key=b"key",
        )
        for index in range(3)
    ]
    db_session.add_all(devices)
    db_session.commit()
    assert count_resource(db_session, tenant.id, QUOTA_DEVICES) == 3

    headers = _jwt_headers(
        jwt_private_key,
        tenant.id,
        [f"tenant:{tenant.id}:admin", "device:create"],
    )
    assert (
        client.get(
            f"/api/v1/devices?app_id={app_row.id}", headers=headers
        ).status_code
        == 200
    )
    assert (
        client.patch(
            f"/api/v1/devices/{devices[0].id}",
            json={"nickname": "renomeado"},
            headers=headers,
        ).status_code
        == 200
    )

    new_device = client.post(
        "/api/v1/devices",
        json=_device_payload(str(app_row.id)),
        headers=headers,
    )
    _assert_fixed_error(new_device, 429, "quota_exceeded", "devices", 1, 3)

    assert (
        client.delete(
            f"/api/v1/devices/{devices[0].id}", headers=headers
        ).status_code
        == 204
    )


def test_service_token_and_jwt_share_same_enforcement(
    db_session, jwt_private_key
):
    tenant = _create_tenant(db_session)
    _set_quota(db_session, tenant.id, QUOTA_APPLICATIONS, 0)
    jwt_headers = _jwt_headers(
        jwt_private_key, tenant.id, [f"tenant:{tenant.id}:admin"]
    )
    for headers in (jwt_headers, {"X-Service-Token": SERVICE_TOKEN}):
        response = client.post(
            f"/api/v1/tenant/{tenant.id}/applications",
            json=_app_payload(),
            headers=headers,
        )
        _assert_fixed_error(
            response, 403, "feature_disabled", "applications", 0, 0
        )


def test_tenant_rate_limit_429_headers_and_fail_closed_503(
    db_session, monkeypatch
):
    from control_api.redis_client import get_redis

    redis_client = get_redis()
    tenant = _create_tenant(db_session)
    key = f"tenant:rl:{tenant.id}"
    redis_client.delete(key)

    monkeypatch.setattr(settings, "ext_api_rate_limit_default", "1/minute")
    first = client.post(
        f"/api/v1/tenant/{tenant.id}/applications",
        json=_app_payload("A"),
    )
    assert first.status_code == 201
    second = client.post(
        f"/api/v1/tenant/{tenant.id}/applications",
        json=_app_payload("B"),
    )
    assert second.status_code == 429
    assert second.json() == {"detail": "Rate limit exceeded"}
    assert second.headers["X-RateLimit-Limit"] == "1"
    assert second.headers["X-RateLimit-Remaining"] == "0"
    assert int(second.headers["Retry-After"]) >= 1
    redis_client.delete(key)

    class BrokenRedis:
        def eval(self, *args, **kwargs):
            raise redis.ConnectionError("down")

    with patch("control_api.rate_limit.get_redis", return_value=BrokenRedis()):
        unavailable = client.post(
            f"/api/v1/tenant/{tenant.id}/applications",
            json=_app_payload("C"),
        )
    assert unavailable.status_code == 503
    assert unavailable.json() == {"detail": "Rate limit unavailable"}

    monkeypatch.setattr(settings, "ext_rate_limit_fail_open", True)
    with patch("control_api.rate_limit.get_redis", return_value=BrokenRedis()):
        allowed = client.post(
            f"/api/v1/tenant/{tenant.id}/applications",
            json=_app_payload("D"),
        )
    assert allowed.status_code == 201


def test_downlink_route_rate_limited_by_tenant(db_session, monkeypatch):
    from control_api.redis_client import get_redis

    tenant = _create_tenant(db_session)
    app_row = Application(tenant_id=tenant.id, name="App")
    db_session.add(app_row)
    db_session.flush()
    device = Device(
        dev_eui="aabbccddeeff0011",
        app_id=app_row.id,
        device_profile_id=uuid.UUID(PROFILE_ID),
        join_eui="0011223344556677",
        app_key=b"key",
    )
    db_session.add(device)
    db_session.commit()
    get_redis().delete(f"tenant:rl:{tenant.id}")
    monkeypatch.setattr(settings, "ext_api_rate_limit_default", "1/minute")

    first = client.post(
        "/api/v1/downlinks",
        json={
            "dev_eui": device.dev_eui,
            "payload": "AQID",
        },
    )
    assert first.status_code == 202
    second = client.post(
        "/api/v1/downlinks",
        json={"dev_eui": device.dev_eui, "payload": "AQID"},
    )
    assert second.status_code == 429
    assert int(second.headers["Retry-After"]) >= 1


def test_openapi_documents_quota_and_provisioning_errors(db_session):
    with TestClient(app) as test_client:
        spec = test_client.get("/openapi.json").json()
    paths = spec["paths"]
    operations = [
        paths["/api/v1/tenant/{tenant_id}/applications"]["post"],
        paths[
            "/api/v1/tenant/{tenant_id}/applications/"
            "{application_id}/provision"
        ]["post"],
        paths["/api/v1/devices"]["post"],
        paths["/api/v1/downlinks"]["post"],
    ]
    for operation in operations:
        assert {"403", "429", "503"} <= set(operation["responses"])
    provision = paths[
        "/api/v1/tenant/{tenant_id}/applications/" "{application_id}/provision"
    ]["post"]
    assert "pool de portas" in provision["responses"]["503"]["description"]


def test_control_api_maps_resource_exhausted_to_503(db_session):
    import grpc
    from linx_shared.clients.docker_provisioner import ProvisionerClientError

    from control_api.dependencies import get_docker_provisioner_client
    from tests.fakes import FakeProvisionerClient

    tenant = _create_tenant(db_session)
    application = Application(tenant_id=tenant.id, name="Fazenda")
    db_session.add(application)
    db_session.commit()
    fake = FakeProvisionerClient()
    fake.error = ProvisionerClientError(
        "Provisioner error: Nenhuma porta livre no range 8100-9100",
        status_code=503,
        grpc_code=grpc.StatusCode.RESOURCE_EXHAUSTED,
    )
    app.dependency_overrides[get_docker_provisioner_client] = lambda: fake
    try:
        response = client.delete(
            f"/api/v1/tenant/{tenant.id}/applications/{application.id}"
        )
    finally:
        app.dependency_overrides.pop(get_docker_provisioner_client, None)
    assert response.status_code == 503
    assert "Nenhuma porta livre" in response.json()["detail"]
