"""Device profiles no control_api (#334 Fase A)."""

from collections.abc import Generator
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import jwt
import pytest
from chirpstack_api import api
from fastapi.testclient import TestClient
from linx_shared.auth import ACCESS_TOKEN_AUDIENCE, JWT_ISSUER
from linx_shared.core.exceptions import ExternalServiceError
from linx_shared.models.application import Application
from linx_shared.models.tenant import Tenant
from sqlalchemy.orm import Session

from control_api.config import settings
from control_api.dependencies import get_chirpstack_client
from control_api.main import app

SERVICE_TOKEN = "test-service-token-0123456789abcdef"


class FakeChirpStackClient:
    def __init__(self) -> None:
        self.list_calls: list[str] = []
        self.profiles: list[api.DeviceProfileListItem] = []
        self.error: ExternalServiceError | None = None

    def list_device_profiles(
        self, tenant_id: str
    ) -> list[api.DeviceProfileListItem]:
        self.list_calls.append(tenant_id)
        if self.error is not None:
            raise self.error
        return self.profiles


@dataclass
class DeviceProfileContext:
    chirpstack: FakeChirpStackClient


@pytest.fixture
def device_profile_context(
    db_session: Session,
) -> Generator[DeviceProfileContext, None, None]:
    fake = FakeChirpStackClient()

    def override_chirpstack() -> FakeChirpStackClient:
        return fake

    app.dependency_overrides[get_chirpstack_client] = override_chirpstack
    yield DeviceProfileContext(chirpstack=fake)
    app.dependency_overrides.pop(get_chirpstack_client, None)


def _create_application(
    db_session: Session,
    *,
    tenant_name: str = "Tenant Teste",
    app_name: str = "Fazenda",
) -> tuple[Tenant, Application]:
    tenant = Tenant(name=tenant_name, description="")
    db_session.add(tenant)
    db_session.flush()
    application = Application(tenant_id=tenant.id, name=app_name)
    db_session.add(application)
    db_session.commit()
    return tenant, application


def _auth_headers(
    jwt_private_key: str,
    tenant_id,
    *,
    permissions: list[str] | None = None,
    is_admin: bool = False,
) -> dict[str, str]:
    now = datetime.now(timezone.utc)
    claims = {
        "sub": str(uuid4()),
        "type": "access",
        "is_admin": is_admin,
        "permissions": (
            [f"tenant:{tenant_id}:read"]
            if permissions is None
            else permissions
        ),
        "iss": JWT_ISSUER,
        "aud": ACCESS_TOKEN_AUDIENCE,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=5)).timestamp()),
    }
    token = jwt.encode(claims, jwt_private_key, algorithm="RS256")
    return {"Authorization": f"Bearer {token}"}


def _client() -> TestClient:
    return TestClient(app)


def test_list_device_profiles_returns_profiles_of_app_tenant(
    db_session: Session,
    device_profile_context: DeviceProfileContext,
    jwt_private_key: str,
) -> None:
    tenant, application = _create_application(db_session)
    profile_one = uuid4()
    profile_two = uuid4()
    device_profile_context.chirpstack.profiles = [
        api.DeviceProfileListItem(id=str(profile_one), name="profile-1"),
        api.DeviceProfileListItem(id=str(profile_two), name="profile-2"),
    ]

    response = _client().get(
        "/api/v1/device-profile/",
        params={"app_id": str(application.id)},
        headers=_auth_headers(jwt_private_key, tenant.id),
    )

    assert response.status_code == 200
    assert response.json() == [
        {"id": str(profile_one), "name": "profile-1"},
        {"id": str(profile_two), "name": "profile-2"},
    ]
    assert device_profile_context.chirpstack.list_calls == [str(tenant.id)]


def test_list_device_profiles_non_existent_app_returns_404(
    db_session: Session,
    device_profile_context: DeviceProfileContext,
    jwt_private_key: str,
) -> None:
    tenant, _application = _create_application(db_session)

    response = _client().get(
        "/api/v1/device-profile/",
        params={"app_id": str(uuid4())},
        headers=_auth_headers(jwt_private_key, tenant.id),
    )

    assert response.status_code == 404
    assert response.json() == {"detail": "Application not found!"}
    assert device_profile_context.chirpstack.list_calls == []


def test_list_device_profiles_other_tenant_returns_403(
    db_session: Session,
    device_profile_context: DeviceProfileContext,
    jwt_private_key: str,
) -> None:
    tenant_a, _application_a = _create_application(db_session)
    _tenant_b, application_b = _create_application(
        db_session, tenant_name="Tenant B", app_name="App B"
    )

    response = _client().get(
        "/api/v1/device-profile/",
        params={"app_id": str(application_b.id)},
        headers=_auth_headers(jwt_private_key, tenant_a.id),
    )

    assert response.status_code == 403
    assert response.json() == {"detail": "Tenant access denied"}
    assert device_profile_context.chirpstack.list_calls == []


def test_list_device_profiles_missing_permissions_returns_403(
    db_session: Session,
    device_profile_context: DeviceProfileContext,
    jwt_private_key: str,
) -> None:
    tenant, application = _create_application(db_session)

    response = _client().get(
        "/api/v1/device-profile/",
        params={"app_id": str(application.id)},
        headers=_auth_headers(jwt_private_key, tenant.id, permissions=[]),
    )

    assert response.status_code == 403
    assert response.json() == {"detail": "Tenant access denied"}
    assert device_profile_context.chirpstack.list_calls == []


def test_list_device_profiles_tenant_admin_can_read(
    db_session: Session,
    device_profile_context: DeviceProfileContext,
    jwt_private_key: str,
) -> None:
    tenant, application = _create_application(db_session)
    profile = uuid4()
    device_profile_context.chirpstack.profiles = [
        api.DeviceProfileListItem(id=str(profile), name="profile")
    ]

    response = _client().get(
        "/api/v1/device-profile/",
        params={"app_id": str(application.id)},
        headers=_auth_headers(
            jwt_private_key,
            tenant.id,
            permissions=[f"tenant:{tenant.id}:admin"],
        ),
    )

    assert response.status_code == 200
    assert response.json() == [{"id": str(profile), "name": "profile"}]


def test_list_device_profiles_admin_can_access_any_tenant(
    db_session: Session,
    device_profile_context: DeviceProfileContext,
    jwt_private_key: str,
) -> None:
    _tenant, application = _create_application(db_session)
    profile = uuid4()
    device_profile_context.chirpstack.profiles = [
        api.DeviceProfileListItem(id=str(profile), name="profile")
    ]

    response = _client().get(
        "/api/v1/device-profile/",
        params={"app_id": str(application.id)},
        headers=_auth_headers(
            jwt_private_key,
            uuid4(),
            permissions=[],
            is_admin=True,
        ),
    )

    assert response.status_code == 200
    assert response.json() == [{"id": str(profile), "name": "profile"}]


def test_list_device_profiles_chirpstack_failure_returns_502(
    db_session: Session,
    device_profile_context: DeviceProfileContext,
    jwt_private_key: str,
) -> None:
    tenant, application = _create_application(db_session)
    device_profile_context.chirpstack.error = ExternalServiceError(
        "chirpstack", "list_device_profiles", "grpc down"
    )

    response = _client().get(
        "/api/v1/device-profile/",
        params={"app_id": str(application.id)},
        headers=_auth_headers(jwt_private_key, tenant.id),
    )

    assert response.status_code == 502
    assert response.json() == {
        "detail": "Failed to list device profiles: grpc down"
    }


def test_device_profile_without_trailing_slash_redirects(
    db_session: Session,
    device_profile_context: DeviceProfileContext,
    jwt_private_key: str,
) -> None:
    tenant, application = _create_application(db_session)

    response = _client().get(
        "/api/v1/device-profile",
        params={"app_id": str(application.id)},
        headers=_auth_headers(jwt_private_key, tenant.id),
        follow_redirects=False,
    )

    assert response.status_code == 307
    assert "/api/v1/device-profile/?" in response.headers["location"]


def test_device_profile_without_token_returns_401(
    db_session: Session,
    device_profile_context: DeviceProfileContext,
) -> None:
    _tenant, application = _create_application(db_session)

    response = _client().get(
        "/api/v1/device-profile/",
        params={"app_id": str(application.id)},
    )

    assert response.status_code == 401
    assert response.json() == {"detail": "Could not validate credentials"}


def test_device_profile_with_invalid_jwt_returns_401(
    db_session: Session,
    device_profile_context: DeviceProfileContext,
) -> None:
    _tenant, application = _create_application(db_session)

    response = _client().get(
        "/api/v1/device-profile/",
        params={"app_id": str(application.id)},
        headers={"Authorization": "Bearer not-a-jwt"},
    )

    assert response.status_code == 401
    assert response.json() == {"detail": "Could not validate credentials"}


def test_device_profile_with_wrong_service_token_returns_401(
    db_session: Session,
    device_profile_context: DeviceProfileContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _tenant, application = _create_application(db_session)
    monkeypatch.setattr(settings, "service_token", SERVICE_TOKEN)

    response = _client().get(
        "/api/v1/device-profile/",
        params={"app_id": str(application.id)},
        headers={"X-Service-Token": "wrong-token"},
    )

    assert response.status_code == 401
    assert response.json() == {"detail": "Could not validate credentials"}


def test_invalid_bearer_does_not_fall_back_to_service_token(
    db_session: Session,
    device_profile_context: DeviceProfileContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _tenant, application = _create_application(db_session)
    monkeypatch.setattr(settings, "service_token", SERVICE_TOKEN)

    response = _client().get(
        "/api/v1/device-profile/",
        params={"app_id": str(application.id)},
        headers={
            "Authorization": "Bearer not-a-jwt",
            "X-Service-Token": SERVICE_TOKEN,
        },
    )

    assert response.status_code == 401
    assert response.json() == {"detail": "Could not validate credentials"}


def test_device_profile_with_service_token_reaches_handler(
    db_session: Session,
    device_profile_context: DeviceProfileContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _tenant, application = _create_application(db_session)
    monkeypatch.setattr(settings, "service_token", SERVICE_TOKEN)

    response = _client().get(
        "/api/v1/device-profile/",
        params={"app_id": str(application.id)},
        headers={"X-Service-Token": SERVICE_TOKEN},
    )

    assert response.status_code == 200
    assert device_profile_context.chirpstack.list_calls == [
        str(application.tenant_id)
    ]


def test_device_profile_with_unconfigured_service_token_returns_503(
    db_session: Session,
    device_profile_context: DeviceProfileContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _tenant, application = _create_application(db_session)
    monkeypatch.setattr(settings, "service_token", "")

    response = _client().get(
        "/api/v1/device-profile/",
        params={"app_id": str(application.id)},
        headers={"X-Service-Token": SERVICE_TOKEN},
    )

    assert response.status_code == 503
    assert response.json() == {"detail": "Service token is not configured"}
