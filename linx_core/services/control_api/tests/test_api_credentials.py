from datetime import datetime, timedelta, timezone
from uuid import uuid4

import jwt
import pytest
from fastapi.testclient import TestClient
from linx_shared.api_keys import (
    KEY_PREFIX,
    hash_api_key,
    key_prefix_from_key,
    verify_api_key,
)
from linx_shared.auth import ACCESS_TOKEN_AUDIENCE, JWT_ISSUER
from linx_shared.models.api_credential import ApiCredential
from linx_shared.models.application import Application
from linx_shared.models.tenant import Tenant

from control_api.services.api_credential_service import (
    ApiCredentialService,
    ExpirationInPastError,
    InvalidApiKeyError,
    InvalidScopeError,
)
from control_api.config import settings
from control_api.main import app
from control_api.redis_client import get_redis

client = TestClient(app)

CACHE_KEY = "ext:cred:{prefix}"
LAST_USED_KEY = "ext:lastused:{credential_id}"


@pytest.fixture
def application(db_session):
    tenant = Tenant(id=uuid4(), name="ACME")
    application = Application(id=uuid4(), tenant_id=tenant.id, name="Fábrica")
    db_session.add_all([tenant, application])
    db_session.commit()
    return application


@pytest.fixture
def redis_client():
    client = get_redis()
    yield client


def _service(redis_client, now=None):
    return ApiCredentialService(redis_client=redis_client, now=now)


def _row(db_session, credential_id):
    db_session.expire_all()
    return db_session.get(ApiCredential, credential_id)


def test_create_persists_only_prefix_hash(
    db_session, application, redis_client
):
    service = _service(redis_client)
    credential, full_key = service.create(
        db_session,
        application_id=application.id,
        name="Integração",
        scopes=["devices:read", "telemetry:read"],
        expires_at=None,
        created_by=None,
    )

    assert full_key.startswith(KEY_PREFIX)
    assert credential.key_prefix == key_prefix_from_key(full_key)
    assert credential.key_prefix != full_key

    row = _row(db_session, credential.id)
    assert row is not None
    assert row.key_prefix == key_prefix_from_key(full_key)
    assert row.key_hash == hash_api_key(full_key, settings.linx_key_pepper)
    assert verify_api_key(full_key, row.key_hash, settings.linx_key_pepper)
    assert row.hash_version == 1
    assert row.scopes == ["devices:read", "telemetry:read"]

    for column in row.__table__.columns:
        value = getattr(row, column.name)
        assert value != full_key
    assert full_key not in row.key_prefix


def test_list_never_returns_key_or_hash(db_session, application, redis_client):
    service = _service(redis_client)
    first, _ = service.create(
        db_session,
        application_id=application.id,
        name="Primeira",
        scopes=["devices:read"],
        expires_at=None,
        created_by=None,
    )
    second, _ = service.create(
        db_session,
        application_id=application.id,
        name="Segunda",
        scopes=["apps:read"],
        expires_at=None,
        created_by=None,
    )

    listed = service.list(db_session, application.id)

    assert {item.id for item in listed} == {first.id, second.id}
    for item in listed:
        assert item.key_prefix.startswith(KEY_PREFIX)
        assert item.key_hash is None
        assert not hasattr(item, "key")

    # A listagem não apaga nem expõe o hash persistido.
    row = _row(db_session, first.id)
    assert row is not None
    assert row.key_hash is not None


def test_create_expires_in_past_422(db_session, application, redis_client):
    service = _service(redis_client)
    past = datetime.now(timezone.utc) - timedelta(minutes=1)

    with pytest.raises(ExpirationInPastError) as excinfo:
        service.create(
            db_session,
            application_id=application.id,
            name="Expirada",
            scopes=["devices:read"],
            expires_at=past,
            created_by=None,
        )

    assert excinfo.value.status_code == 422


def test_create_invalid_scope_422(db_session, application, redis_client):
    service = _service(redis_client)

    with pytest.raises(InvalidScopeError) as excinfo:
        service.create(
            db_session,
            application_id=application.id,
            name="Inválida",
            scopes=["devices:read", "nope:write"],
            expires_at=None,
            created_by=None,
        )

    assert excinfo.value.status_code == 422


def test_rotate_revokes_old_and_sets_rotated_from(
    db_session, application, redis_client
):
    service = _service(redis_client)
    old, old_key = service.create(
        db_session,
        application_id=application.id,
        name="Rotação",
        scopes=["devices:write"],
        expires_at=None,
        created_by=None,
    )
    redis_client.set(CACHE_KEY.format(prefix=old.key_prefix), "cached")

    new, new_key = service.rotate(db_session, old.id)

    assert new.id != old.id
    assert new_key != old_key
    assert new.rotated_from_id == old.id
    assert new.application_id == application.id
    assert new.scopes == ["devices:write"]

    old_row = _row(db_session, old.id)
    assert old_row is not None
    assert old_row.revoked_at is not None

    new_row = _row(db_session, new.id)
    assert new_row is not None
    assert new_row.revoked_at is None

    assert redis_client.exists(CACHE_KEY.format(prefix=old.key_prefix)) == 0

    assert service.validate(new_key, session=db_session)["credential_id"] == (
        new.id
    )
    with pytest.raises(InvalidApiKeyError):
        service.validate(old_key, session=db_session)


def test_rotate_expired_yields_valid_key(
    db_session, application, redis_client
):
    service = _service(redis_client)
    credential, _ = service.create(
        db_session,
        application_id=application.id,
        name="Expirada",
        scopes=["devices:read"],
        expires_at=None,
        created_by=None,
    )
    # A criação rejeita expiração passada, então forçamos no banco.
    credential.expires_at = datetime.now(timezone.utc) - timedelta(minutes=5)
    db_session.commit()

    new, new_key = service.rotate(db_session, credential.id)

    assert new.expires_at is None
    validated = service.validate(new_key, session=db_session)
    assert validated["credential_id"] == new.id
    assert validated["expires_at"] is None


def test_revoke_idempotent(db_session, application, redis_client):
    service = _service(redis_client)
    credential, _ = service.create(
        db_session,
        application_id=application.id,
        name="Revogação",
        scopes=["devices:read"],
        expires_at=None,
        created_by=None,
    )
    redis_client.set(CACHE_KEY.format(prefix=credential.key_prefix), "cached")

    service.revoke(db_session, credential.id)
    first = _row(db_session, credential.id).revoked_at
    assert first is not None
    assert (
        redis_client.exists(CACHE_KEY.format(prefix=credential.key_prefix))
        == 0
    )

    service.revoke(db_session, credential.id)
    second = _row(db_session, credential.id).revoked_at
    assert second == first


def test_last_used_throttled_once_per_minute(
    db_session, application, redis_client
):
    clock = [datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)]
    service = _service(redis_client, now=lambda: clock[0])
    credential, _ = service.create(
        db_session,
        application_id=application.id,
        name="Throttle",
        scopes=["devices:read"],
        expires_at=None,
        created_by=None,
    )
    redis_key = LAST_USED_KEY.format(credential_id=credential.id)
    redis_client.delete(redis_key)

    service.touch_last_used(credential.id, session=db_session)
    first = _row(db_session, credential.id).last_used_at
    assert first == clock[0]
    assert redis_client.exists(redis_key) == 1
    ttl = redis_client.ttl(redis_key)
    assert 0 < ttl <= 60

    clock[0] = clock[0] + timedelta(seconds=1)
    service.touch_last_used(credential.id, session=db_session)
    assert _row(db_session, credential.id).last_used_at == first

    redis_client.delete(redis_key)
    clock[0] = clock[0] + timedelta(seconds=61)
    service.touch_last_used(credential.id, session=db_session)
    assert _row(db_session, credential.id).last_used_at == clock[0]

    redis_client.delete(redis_key)


# --- Rotas JWT de gestão de credenciais (#367) ---


def _credentials_url(tenant_id, application_id) -> str:
    return (
        f"/api/v1/tenant/{tenant_id}/applications/{application_id}"
        "/credentials"
    )


def _jwt_headers(
    jwt_private_key: str,
    tenant_id,
    *,
    is_admin: bool = False,
    permissions: list[str] | None = None,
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


def _admin_headers(jwt_private_key: str, tenant_id) -> dict[str, str]:
    return _jwt_headers(
        jwt_private_key,
        tenant_id,
        permissions=[f"tenant:{tenant_id}:admin"],
    )


def _create_credential(
    application, jwt_private_key: str, *, name: str = "Integração"
) -> dict:
    headers = _admin_headers(jwt_private_key, application.tenant_id)
    response = client.post(
        _credentials_url(application.tenant_id, application.id),
        json={"name": name, "scopes": ["devices:read"]},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_admin_creates_credential(application, jwt_private_key):
    headers = _admin_headers(jwt_private_key, application.tenant_id)

    response = client.post(
        _credentials_url(application.tenant_id, application.id),
        json={
            "name": "Integração",
            "scopes": ["devices:read", "telemetry:read"],
        },
        headers=headers,
    )

    assert response.status_code == 201, response.text
    data = response.json()
    assert data["key"].startswith(KEY_PREFIX)
    assert data["key_prefix"] == key_prefix_from_key(data["key"])
    assert data["key_prefix"] != data["key"]
    assert data["name"] == "Integração"
    assert data["scopes"] == ["devices:read", "telemetry:read"]
    assert data["expires_at"] is None
    assert data["revoked_at"] is None
    assert "key_hash" not in data


def test_member_cannot_create(application, jwt_private_key):
    headers = _jwt_headers(
        jwt_private_key,
        application.tenant_id,
        permissions=[f"tenant:{application.tenant_id}:read"],
    )

    response = client.post(
        _credentials_url(application.tenant_id, application.id),
        json={"name": "Sem permissão", "scopes": ["devices:read"]},
        headers=headers,
    )

    assert response.status_code == 403
    assert response.json() == {"detail": "Tenant admin privileges required"}


def test_create_returns_key_once(application, jwt_private_key):
    created = _create_credential(application, jwt_private_key)
    full_key = created["key"]

    listing = client.get(
        _credentials_url(application.tenant_id, application.id),
        headers=_jwt_headers(jwt_private_key, application.tenant_id),
    )

    assert listing.status_code == 200, listing.text
    items = listing.json()
    assert len(items) == 1
    assert items[0]["id"] == created["id"]
    assert items[0]["key_prefix"] == created["key_prefix"]
    assert "key" not in items[0]
    assert "key_hash" not in items[0]
    assert full_key not in listing.text


def test_rotate_returns_new_key_once(application, jwt_private_key):
    created = _create_credential(application, jwt_private_key)
    headers = _admin_headers(jwt_private_key, application.tenant_id)

    response = client.post(
        f"{_credentials_url(application.tenant_id, application.id)}"
        f"/{created['id']}/rotate",
        headers=headers,
    )

    assert response.status_code == 200, response.text
    rotated = response.json()
    assert rotated["key"].startswith(KEY_PREFIX)
    assert rotated["key"] != created["key"]
    assert rotated["key_prefix"] == key_prefix_from_key(rotated["key"])
    assert rotated["key_prefix"] != created["key_prefix"]
    assert rotated["id"] != created["id"]
    assert "key_hash" not in rotated

    listing = client.get(
        _credentials_url(application.tenant_id, application.id),
        headers=_jwt_headers(jwt_private_key, application.tenant_id),
    )
    assert listing.status_code == 200, listing.text
    by_id = {item["id"]: item for item in listing.json()}
    assert by_id[created["id"]]["revoked_at"] is not None
    assert by_id[rotated["id"]]["revoked_at"] is None
    assert rotated["key"] not in listing.text
    assert all("key" not in item for item in listing.json())


def test_revoke(application, jwt_private_key):
    created = _create_credential(application, jwt_private_key)
    headers = _admin_headers(jwt_private_key, application.tenant_id)
    url = (
        f"{_credentials_url(application.tenant_id, application.id)}"
        f"/{created['id']}"
    )

    response = client.delete(url, headers=headers)
    assert response.status_code == 204

    listing = client.get(
        _credentials_url(application.tenant_id, application.id),
        headers=_jwt_headers(jwt_private_key, application.tenant_id),
    )
    assert listing.status_code == 200, listing.text
    assert listing.json()[0]["revoked_at"] is not None

    # Revogação é idempotente.
    assert client.delete(url, headers=headers).status_code == 204


def test_application_from_other_tenant_returns_404(
    db_session, application, jwt_private_key
):
    other_tenant = Tenant(id=uuid4(), name="Outro")
    other_application = Application(
        id=uuid4(), tenant_id=other_tenant.id, name="Alheia"
    )
    db_session.add_all([other_tenant, other_application])
    db_session.commit()

    headers = _admin_headers(jwt_private_key, application.tenant_id)
    response = client.post(
        _credentials_url(application.tenant_id, other_application.id),
        json={"name": "Hijack", "scopes": ["devices:read"]},
        headers=headers,
    )

    assert response.status_code == 404
    assert response.json() == {"detail": "Application not found!"}
