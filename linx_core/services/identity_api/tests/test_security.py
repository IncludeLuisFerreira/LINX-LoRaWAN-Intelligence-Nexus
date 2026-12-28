from datetime import datetime, timezone
from uuid import UUID, uuid4

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import HTTPException
from linx_shared.models.tenant import Tenant
from linx_shared.models.tenant_user import TenantUser
from linx_shared.models.user import User

from identity_api.config import settings
from identity_api.security import (
    ACCESS_TOKEN_AUDIENCE,
    ADMIN_PERMISSIONS,
    JWT_ISSUER,
    REFRESH_TOKEN_AUDIENCE,
    WS_TICKET_AUDIENCE,
    create_access_token,
    create_refresh_token,
    create_ws_ticket,
    decode_access_token,
    decode_refresh_token,
    ensure_service_token_configured,
    hash_password,
    verify_password,
    verify_service_token,
)
from tests._jwt_helpers import encode_alg_none


def _now() -> int:
    return int(datetime.now(timezone.utc).timestamp())


def _encode_refresh(
    subject: str,
    *,
    token_type: str = "refresh",
    expires_in: int = 604800,
    include_exp: bool = True,
    issuer: str | None = JWT_ISSUER,
    audience: str | None = REFRESH_TOKEN_AUDIENCE,
) -> str:
    now = _now()
    claims: dict = {
        "sub": subject,
        "type": token_type,
        "jti": str(uuid4()),
        "iat": now,
    }
    if issuer is not None:
        claims["iss"] = issuer
    if audience is not None:
        claims["aud"] = audience
    if include_exp:
        claims["exp"] = now + expires_in
    return jwt.encode(claims, settings.jwt_private_key, algorithm="RS256")


def _public_key() -> str:
    key = serialization.load_pem_private_key(
        settings.jwt_private_key.encode(), password=None
    )
    return (
        key.public_key()
        .public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode()
    )


def _claims(token: str) -> dict:
    # PyJWT 2.15 recusa tokens com aud quando o audience não é informado.
    # Os testes inspecionam claims de tipos diferentes; a audiência é
    # verificada explicitamente nos testes de validação.
    return jwt.decode(
        token,
        _public_key(),
        algorithms=["RS256"],
        options={"verify_aud": False},
    )


def _user(is_admin: bool = False) -> User:
    return User(
        id=uuid4(),
        email="user@example.com",
        password_hash="unused",
        is_admin=is_admin,
    )


def test_verify_password_accepts_matching_hash():
    hashed = hash_password("secret12345")
    assert verify_password("secret12345", hashed) is True


def test_verify_password_rejects_wrong_password():
    hashed = hash_password("secret12345")
    assert verify_password("wrong", hashed) is False


def test_verify_password_rejects_malformed_hash():
    assert verify_password("secret12345", "not-a-hash") is False


def test_access_token_has_expected_claims_and_ttl():
    user = _user(is_admin=True)
    claims = _claims(create_access_token(user))
    assert claims["sub"] == str(user.id)
    assert claims["email"] == "user@example.com"
    assert claims["is_admin"] is True
    assert claims["type"] == "access"
    assert claims["exp"] - claims["iat"] == 900
    assert "jti" not in claims
    assert claims["permissions"] == ADMIN_PERMISSIONS


def test_access_token_member_permissions_come_from_memberships(db_session):
    user = _user()
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    tenant = Tenant(id=uuid4(), name="Tenant RBAC", description="")
    db_session.add(tenant)
    db_session.add(
        TenantUser(
            tenant_id=tenant.id,
            user_id=user.id,
            is_device_admin=True,
        )
    )
    db_session.commit()

    permissions = _claims(create_access_token(user, db_session))["permissions"]

    assert f"tenant:{tenant.id}:read" in permissions
    assert f"tenant:{tenant.id}:admin" not in permissions
    assert f"device:{tenant.id}:create" in permissions
    assert "device:read" in permissions
    assert "user:read" not in permissions


def test_access_token_allows_downlink_for_device_admin(db_session):
    user = _user()
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    tenant = Tenant(id=uuid4(), name="Tenant Downlink", description="")
    db_session.add(tenant)
    db_session.add(
        TenantUser(
            tenant_id=tenant.id,
            user_id=user.id,
            is_device_admin=True,
        )
    )
    db_session.commit()

    permissions = _claims(create_access_token(user, db_session))["permissions"]

    assert "downlink:create" in permissions


def test_admin_permissions_include_downlink():
    assert "downlink:create" in ADMIN_PERMISSIONS


def test_refresh_token_has_jti_and_ttl():
    user = _user()
    claims = _claims(create_refresh_token(user))
    assert claims["sub"] == str(user.id)
    assert claims["type"] == "refresh"
    assert claims["exp"] - claims["iat"] == 604800
    assert UUID(claims["jti"]).version == 4


def test_refresh_jti_is_unique_per_issue():
    user = _user()
    first = _claims(create_refresh_token(user))["jti"]
    second = _claims(create_refresh_token(user))["jti"]
    assert first != second


def test_tokens_use_rs256():
    user = _user()
    assert (
        jwt.get_unverified_header(create_access_token(user))["alg"] == "RS256"
    )
    assert (
        jwt.get_unverified_header(create_refresh_token(user))["alg"] == "RS256"
    )


def test_access_token_claims_include_issuer_and_audience():
    claims = _claims(create_access_token(_user()))
    assert claims["iss"] == JWT_ISSUER
    assert claims["aud"] == ACCESS_TOKEN_AUDIENCE


def test_refresh_token_claims_include_issuer_and_audience():
    claims = _claims(create_refresh_token(_user()))
    assert claims["iss"] == JWT_ISSUER
    assert claims["aud"] == REFRESH_TOKEN_AUDIENCE


def test_ws_ticket_claims_include_issuer_and_audience():
    claims = _claims(create_ws_ticket(_user(), "app-1"))
    assert claims["iss"] == JWT_ISSUER
    assert claims["aud"] == WS_TICKET_AUDIENCE


@pytest.mark.parametrize(
    "issuer,audience",
    [
        (None, REFRESH_TOKEN_AUDIENCE),
        ("other-issuer", REFRESH_TOKEN_AUDIENCE),
        (JWT_ISSUER, ACCESS_TOKEN_AUDIENCE),
        (JWT_ISSUER, None),
    ],
    ids=["missing-iss", "wrong-iss", "access-audience", "missing-aud"],
)
def test_decode_refresh_token_rejects_invalid_issuer_or_audience(
    issuer, audience
):
    token = _encode_refresh(str(uuid4()), issuer=issuer, audience=audience)
    with pytest.raises(ValueError):
        decode_refresh_token(token)


def _encode_refresh_without_jti(subject: str) -> str:
    now = _now()
    return jwt.encode(
        {
            "sub": subject,
            "type": "refresh",
            "iat": now,
            "exp": now + 604800,
            "iss": JWT_ISSUER,
            "aud": REFRESH_TOKEN_AUDIENCE,
        },
        settings.jwt_private_key,
        algorithm="RS256",
    )


def test_decode_refresh_token_returns_subject_and_jti():
    user = _user()
    subject, jti = decode_refresh_token(create_refresh_token(user))
    assert subject == user.id
    assert UUID(jti).version == 4


def test_decode_refresh_token_rejects_token_without_jti():
    token = _encode_refresh_without_jti(str(uuid4()))
    with pytest.raises(ValueError):
        decode_refresh_token(token)


def test_decode_refresh_token_rejects_access_token():
    with pytest.raises(ValueError):
        decode_refresh_token(create_access_token(_user()))


def test_decode_refresh_token_rejects_expired_token():
    token = _encode_refresh(str(uuid4()), expires_in=-1)
    with pytest.raises(ValueError):
        decode_refresh_token(token)


def test_decode_refresh_token_rejects_token_without_exp():
    token = _encode_refresh(str(uuid4()), include_exp=False)
    with pytest.raises(ValueError):
        decode_refresh_token(token)


def test_decode_refresh_token_rejects_token_without_type():
    token = jwt.encode(
        {
            "sub": str(uuid4()),
            "exp": _now() + 60,
        },
        settings.jwt_private_key,
        algorithm="RS256",
    )
    with pytest.raises(ValueError):
        decode_refresh_token(token)


def test_decode_refresh_token_rejects_token_signed_with_other_key():
    other_key = rsa.generate_private_key(
        public_exponent=65537,
        key_size=2048,
    )
    token = jwt.encode(
        {
            "sub": str(uuid4()),
            "type": "refresh",
            "exp": _now() + 60,
        },
        other_key,
        algorithm="RS256",
    )
    with pytest.raises(ValueError):
        decode_refresh_token(token)


def test_decode_refresh_token_rejects_hs256_token():
    token = jwt.encode(
        {
            "sub": str(uuid4()),
            "type": "refresh",
            "exp": _now() + 60,
        },
        "x" * 32,
        algorithm="HS256",
    )
    with pytest.raises(ValueError):
        decode_refresh_token(token)


def test_decode_refresh_token_rejects_non_uuid_subject():
    token = _encode_refresh("not-a-uuid")
    with pytest.raises(ValueError):
        decode_refresh_token(token)


def test_decode_access_token_rejects_alg_none():
    token = encode_alg_none(
        token_type="access", audience=ACCESS_TOKEN_AUDIENCE
    )
    with pytest.raises(HTTPException) as exc_info:
        decode_access_token(token)
    assert exc_info.value.status_code == 401


def test_decode_refresh_token_rejects_alg_none():
    token = encode_alg_none()
    with pytest.raises(ValueError):
        decode_refresh_token(token)


def test_ensure_service_token_configured_strips_whitespace(monkeypatch):
    from linx_shared.core.config import settings as shared_settings

    monkeypatch.setattr(shared_settings, "service_token", f"  {'x' * 32}  ")

    ensure_service_token_configured()


def test_verify_service_token_accepts_clean_token_when_config_padded(
    monkeypatch,
):
    from linx_shared.core.config import settings as shared_settings

    monkeypatch.setattr(shared_settings, "service_token", f"  {'x' * 32}  ")

    verify_service_token(x_service_token="x" * 32)


def test_verify_service_token_rejects_wrong_token(monkeypatch):
    from linx_shared.core.config import settings as shared_settings

    monkeypatch.setattr(shared_settings, "service_token", "x" * 32)

    with pytest.raises(HTTPException) as exc:
        verify_service_token(x_service_token="y" * 32)

    assert exc.value.status_code == 401


def test_access_token_includes_tenant_versions_from_redis(
    db_session, monkeypatch
):
    import fakeredis

    user = _user()
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    tenant = Tenant(id=uuid4(), name="Tenant Version", description="")
    db_session.add(tenant)
    db_session.add(TenantUser(tenant_id=tenant.id, user_id=user.id))
    db_session.commit()
    fake_redis = fakeredis.FakeRedis(decode_responses=True)
    fake_redis.set(f"auth:tenant_ver:{user.id}:{tenant.id}", "3")

    claims = _claims(
        create_access_token(user, db_session, redis=fake_redis, sid="sid-1")
    )

    assert claims["ver"] == 0
    assert claims["sid"] == "sid-1"
    assert claims["tenant_ver"] == {str(tenant.id): 3}
