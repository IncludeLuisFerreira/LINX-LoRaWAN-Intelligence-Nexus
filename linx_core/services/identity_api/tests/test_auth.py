from collections.abc import Generator
from datetime import datetime, timezone
from http.cookies import Morsel, SimpleCookie
from uuid import UUID, uuid4

import fakeredis
import jwt
import pytest
from argon2 import PasswordHasher
from cryptography.hazmat.primitives import serialization
from fastapi.testclient import TestClient
from linx_shared.db.base import engine, get_db
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

from identity_api.config import settings
from identity_api.main import app
from identity_api.redis_client import get_redis
from identity_api.security import (
    ACCESS_TOKEN_AUDIENCE,
    JWT_ISSUER,
    REFRESH_TOKEN_AUDIENCE,
    verify_password,
)
from tests._jwt_helpers import encode_alg_none
from tests.auth import AUTH

client = TestClient(app)

LOGIN_URL = "/api/v1/auth/login"
TOKEN_URL = "/api/v1/auth/token"
REFRESH_URL = "/api/v1/auth/refresh"
LOGOUT_URL = "/api/v1/auth/logout"
CSRF_HEADERS = {"X-Requested-With": "XMLHttpRequest"}
INVALID = {"detail": "Invalid email or password"}
INVALID_REFRESH = {"detail": "Invalid refresh token"}
WEAK_HASHER = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)


@pytest.fixture(autouse=True)
def db_connection() -> Generator[Connection, None, None]:
    """Isola cada teste em uma transação revertida ao final."""
    connection = engine.connect()
    transaction = connection.begin()

    def override_get_db() -> Generator[Session, None, None]:
        session = Session(
            bind=connection,
            join_transaction_mode="create_savepoint",
        )
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_get_db
    yield connection
    app.dependency_overrides.pop(get_db, None)
    transaction.rollback()
    connection.close()


@pytest.fixture(autouse=True)
def fake_redis() -> Generator[fakeredis.FakeRedis, None, None]:
    """Redis em memória: a suíte nunca toca um Redis real."""
    fake = fakeredis.FakeRedis(decode_responses=True)

    def override() -> fakeredis.FakeRedis:
        return fake

    app.dependency_overrides[get_redis] = override
    yield fake
    app.dependency_overrides.pop(get_redis, None)
    fake.flushall()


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
    # A audiência é verificada explicitamente nos testes de validação.
    return jwt.decode(
        token,
        _public_key(),
        algorithms=["RS256"],
        options={"verify_aud": False},
    )


def _create_user(
    email: str = "user@example.com",
    password: str = "secret12345",
    active: bool = True,
) -> dict:
    response = client.post(
        "/api/v1/user",
        json={"email": email, "password": password},
        headers=AUTH,
    )
    assert response.status_code == 201
    if not active:
        user_id = response.json()["id"]
        response = client.patch(
            f"/api/v1/user/{user_id}",
            json={"is_active": False},
            headers=AUTH,
        )
        assert response.status_code == 200
    return response.json()


def _login(
    email: str = "user@example.com",
    password: str = "secret12345",
) -> tuple[str, str]:
    """Faz login e devolve (refresh_token, access_token) sem cookie no jar."""
    response = client.post(
        LOGIN_URL,
        json={"email": email, "password": password},
    )
    assert response.status_code == 200
    client.cookies.clear()
    return response.cookies["refresh_token"], response.json()["access_token"]


def _encode_refresh(
    subject: str,
    *,
    expires_in: int = 604800,
    token_type: str = "refresh",
    issuer: str | None = JWT_ISSUER,
    audience: str | None = REFRESH_TOKEN_AUDIENCE,
) -> str:
    now = int(datetime.now(timezone.utc).timestamp())
    claims: dict = {
        "sub": subject,
        "type": token_type,
        "jti": str(uuid4()),
        "iat": now,
        "exp": now + expires_in,
    }
    if issuer is not None:
        claims["iss"] = issuer
    if audience is not None:
        claims["aud"] = audience
    return jwt.encode(claims, settings.jwt_private_key, algorithm="RS256")


def _refresh_cookie(response) -> Morsel[str]:
    """Devolve o cookie de refresh parseado, para assertar atributos."""
    cookie: SimpleCookie = SimpleCookie()
    cookie.load(response.headers["set-cookie"])
    return cookie["refresh_token"]


def _set_password_hash(connection, user_id, password_hash: str) -> None:
    connection.execute(
        text('UPDATE "user" SET password_hash = :hash WHERE id = :id'),
        {"hash": password_hash, "id": user_id},
    )


def _get_password_hash(connection, user_id) -> str:
    return connection.execute(
        text('SELECT password_hash FROM "user" WHERE id = :id'),
        {"id": user_id},
    ).scalar_one()


def _post_refresh(cookie: str | None, *, csrf_header: bool = True):
    """Chama o refresh com um cookie controlado, sem lixo no cookie jar."""
    client.cookies.clear()
    if cookie is not None:
        client.cookies.set("refresh_token", cookie)
    headers = {"X-Requested-With": "XMLHttpRequest"} if csrf_header else {}
    return client.post(REFRESH_URL, headers=headers)


def _assert_refresh_unauthorized(response) -> None:
    assert response.status_code == 401
    assert response.json() == INVALID_REFRESH
    assert response.headers["www-authenticate"] == "Bearer"
    assert "set-cookie" not in response.headers


def test_login_json_returns_access_and_sets_refresh_cookie():
    user = _create_user()
    response = client.post(
        LOGIN_URL,
        json={"email": user["email"], "password": "secret12345"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["token_type"] == "bearer"
    assert body["expires_in"] == 900
    assert "refresh_token" not in body

    access = _claims(body["access_token"])
    assert access["sub"] == user["id"]
    assert access["email"] == "user@example.com"
    assert access["is_admin"] is False
    assert access["type"] == "access"
    assert access["iss"] == JWT_ISSUER
    assert access["aud"] == ACCESS_TOKEN_AUDIENCE
    assert access["exp"] - access["iat"] == 900

    refresh = _claims(response.cookies["refresh_token"])
    assert refresh["sub"] == user["id"]
    assert refresh["type"] == "refresh"
    assert refresh["iss"] == JWT_ISSUER
    assert refresh["aud"] == REFRESH_TOKEN_AUDIENCE
    assert refresh["exp"] - refresh["iat"] == 604800
    assert UUID(refresh["jti"]).version == 4

    cookie = _refresh_cookie(response)
    assert cookie["httponly"]
    assert cookie["samesite"] == "lax"
    assert cookie["path"] == "/api/v1/auth"
    assert cookie["max-age"] == "604800"
    assert not cookie["secure"]
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["pragma"] == "no-cache"


def test_login_json_does_not_require_service_token():
    _create_user()
    response = client.post(
        LOGIN_URL,
        json={"email": "user@example.com", "password": "secret12345"},
    )
    assert response.status_code == 200


def test_login_json_wrong_password_returns_401_without_cookie():
    _create_user()
    response = client.post(
        LOGIN_URL,
        json={"email": "user@example.com", "password": "wrong"},
    )
    assert response.status_code == 401
    assert response.json() == INVALID
    assert response.headers["www-authenticate"] == "Bearer"
    assert "set-cookie" not in response.headers


def test_login_json_unknown_email_returns_401():
    response = client.post(
        LOGIN_URL,
        json={"email": "nobody@example.com", "password": "secret12345"},
    )
    assert response.status_code == 401
    assert response.json() == INVALID


def test_login_rehashes_outdated_password_hash(db_connection):
    user = _create_user()
    weak_hash = WEAK_HASHER.hash("secret12345")
    _set_password_hash(db_connection, UUID(user["id"]), weak_hash)

    response = client.post(
        LOGIN_URL,
        json={"email": user["email"], "password": "secret12345"},
    )

    assert response.status_code == 200
    stored = _get_password_hash(db_connection, UUID(user["id"]))
    assert stored != weak_hash
    assert stored.startswith("$argon2id$")
    assert verify_password("secret12345", stored)


def test_token_form_rehashes_outdated_password_hash(db_connection):
    user = _create_user()
    weak_hash = WEAK_HASHER.hash("secret12345")
    _set_password_hash(db_connection, UUID(user["id"]), weak_hash)

    response = client.post(
        TOKEN_URL,
        headers=CSRF_HEADERS,
        data={"username": user["email"], "password": "secret12345"},
    )

    assert response.status_code == 200
    assert _get_password_hash(db_connection, UUID(user["id"])) != weak_hash


def test_login_does_not_rehash_current_password_hash(db_connection):
    user = _create_user()
    before = _get_password_hash(db_connection, UUID(user["id"]))

    response = client.post(
        LOGIN_URL,
        json={"email": user["email"], "password": "secret12345"},
    )

    assert response.status_code == 200
    assert _get_password_hash(db_connection, UUID(user["id"])) == before


def test_login_json_inactive_user_returns_401():
    _create_user(active=False)
    response = client.post(
        LOGIN_URL,
        json={"email": "user@example.com", "password": "secret12345"},
    )
    assert response.status_code == 401
    assert response.json() == INVALID


def test_login_json_is_case_insensitive():
    _create_user(email="user@example.com")
    response = client.post(
        LOGIN_URL,
        json={"email": "  USER@EXAMPLE.COM ", "password": "secret12345"},
    )
    assert response.status_code == 200


def test_login_json_strips_whitespace_from_email():
    _create_user(email="user@example.com", password="secret12345")
    response = client.post(
        LOGIN_URL,
        json={"email": " user@example.com ", "password": "secret12345"},
    )
    assert response.status_code == 200


def test_login_json_preserves_password_whitespace():
    _create_user(email="spaces@example.com", password=" secret12345 ")
    response = client.post(
        LOGIN_URL,
        json={"email": "spaces@example.com", "password": " secret12345 "},
    )
    assert response.status_code == 200

    response = client.post(
        LOGIN_URL,
        json={"email": "spaces@example.com", "password": "secret12345"},
    )
    assert response.status_code == 401


def test_login_json_rejects_invalid_payload():
    response = client.post(
        LOGIN_URL,
        json={"email": "not-an-email", "password": ""},
    )
    assert response.status_code == 422


def test_login_json_rejects_malformed_json():
    response = client.post(
        LOGIN_URL,
        content='{"email":',
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 422


def test_login_json_rejects_password_over_128_chars():
    response = client.post(
        LOGIN_URL,
        json={"email": "user@example.com", "password": "x" * 129},
    )
    assert response.status_code == 422


def _login_cookie(monkeypatch, environment: str, site_url: str):
    from identity_api.config import settings as identity_settings

    monkeypatch.setattr(identity_settings, "environment", environment)
    monkeypatch.setattr(identity_settings, "site_url", site_url)
    _create_user()
    response = client.post(
        LOGIN_URL,
        json={"email": "user@example.com", "password": "secret12345"},
    )
    assert response.status_code == 200
    return _refresh_cookie(response)


def test_refresh_cookie_is_secure_and_strict_in_production(monkeypatch):
    cookie = _login_cookie(
        monkeypatch, "production", "https://app.example.com"
    )
    assert cookie["secure"]
    assert cookie["samesite"] == "strict"


def test_refresh_cookie_secure_follows_site_url_not_environment(
    monkeypatch,
):
    # `Secure` vem de `site_url` (http => inseguro), mesmo em produção.
    cookie = _login_cookie(monkeypatch, "production", "http://app.example.com")
    assert not cookie["secure"]
    assert cookie["samesite"] == "strict"


def test_refresh_cookie_secure_is_case_insensitive_for_scheme(monkeypatch):
    # O esquema pode vir em maiúsculas; `Secure` continua derivado de https.
    cookie = _login_cookie(
        monkeypatch, "production", "HTTPS://app.example.com"
    )
    assert cookie["secure"]


def test_refresh_cookie_is_lax_without_secure_in_development(monkeypatch):
    cookie = _login_cookie(monkeypatch, "development", "http://localhost:4321")
    assert cookie["samesite"] == "lax"
    assert not cookie["secure"]


def test_refresh_cookie_is_secure_but_lax_in_staging(monkeypatch):
    cookie = _login_cookie(
        monkeypatch, "staging", "https://staging.example.com"
    )
    assert cookie["secure"]
    assert cookie["samesite"] == "lax"


def test_refresh_jti_is_unique_across_logins():
    _create_user()
    first = client.post(
        LOGIN_URL,
        json={"email": "user@example.com", "password": "secret12345"},
    )
    second = client.post(
        LOGIN_URL,
        json={"email": "user@example.com", "password": "secret12345"},
    )
    assert (
        _claims(first.cookies["refresh_token"])["jti"]
        != _claims(second.cookies["refresh_token"])["jti"]
    )


def test_token_form_returns_same_contract():
    _create_user()
    response = client.post(
        TOKEN_URL,
        headers=CSRF_HEADERS,
        data={"username": "user@example.com", "password": "secret12345"},
    )
    assert response.status_code == 200
    assert response.json()["token_type"] == "bearer"
    assert response.json()["expires_in"] == 900
    assert "refresh_token" not in response.json()
    assert "refresh_token" in response.cookies
    assert (
        jwt.get_unverified_header(response.json()["access_token"])["alg"]
        == "RS256"
    )
    assert (
        jwt.get_unverified_header(response.cookies["refresh_token"])["alg"]
        == "RS256"
    )


def test_token_form_without_csrf_header_returns_403():
    _create_user()
    response = client.post(
        TOKEN_URL,
        data={"username": "user@example.com", "password": "secret12345"},
    )
    assert response.status_code == 403
    assert response.json() == {"detail": "Missing or invalid anti-CSRF header"}
    assert "set-cookie" not in response.headers


def test_token_form_accepts_case_insensitive_csrf_header():
    _create_user()
    response = client.post(
        TOKEN_URL,
        headers={"x-requested-with": "XMLHttpRequest"},
        data={"username": "user@example.com", "password": "secret12345"},
    )
    assert response.status_code == 200


def test_token_form_wrong_password_returns_401():
    _create_user()
    response = client.post(
        TOKEN_URL,
        headers=CSRF_HEADERS,
        data={"username": "user@example.com", "password": "wrong"},
    )
    assert response.status_code == 401
    assert response.json() == INVALID
    assert response.headers["www-authenticate"] == "Bearer"
    assert "set-cookie" not in response.headers


def test_token_form_unknown_email_returns_401():
    response = client.post(
        TOKEN_URL,
        headers=CSRF_HEADERS,
        data={"username": "nobody@example.com", "password": "secret12345"},
    )
    assert response.status_code == 401
    assert response.json() == INVALID


def test_token_form_inactive_user_returns_401():
    _create_user(active=False)
    response = client.post(
        TOKEN_URL,
        headers=CSRF_HEADERS,
        data={"username": "user@example.com", "password": "secret12345"},
    )
    assert response.status_code == 401
    assert response.json() == INVALID


def test_token_form_preserves_password_whitespace():
    _create_user(email="spaces@example.com", password=" secret12345 ")
    response = client.post(
        TOKEN_URL,
        headers=CSRF_HEADERS,
        data={"username": "spaces@example.com", "password": " secret12345 "},
    )
    assert response.status_code == 200

    response = client.post(
        TOKEN_URL,
        headers=CSRF_HEADERS,
        data={"username": "spaces@example.com", "password": "secret12345"},
    )
    assert response.status_code == 401


def test_token_form_empty_password_returns_422():
    response = client.post(
        TOKEN_URL,
        headers=CSRF_HEADERS,
        data={"username": "user@example.com", "password": ""},
    )
    assert response.status_code == 422


def test_token_form_password_over_128_returns_401():
    _create_user()
    response = client.post(
        TOKEN_URL,
        headers=CSRF_HEADERS,
        data={"username": "user@example.com", "password": "x" * 129},
    )
    assert response.status_code == 401
    assert response.json() == INVALID


def test_token_form_missing_fields_returns_422():
    response = client.post(TOKEN_URL, headers=CSRF_HEADERS, data={})
    assert response.status_code == 422


def test_token_form_malformed_email_returns_401():
    response = client.post(
        TOKEN_URL,
        headers=CSRF_HEADERS,
        data={"username": "not-an-email", "password": "secret12345"},
    )
    assert response.status_code == 401
    assert response.json() == INVALID


def test_token_form_is_case_insensitive():
    _create_user()
    response = client.post(
        TOKEN_URL,
        headers=CSRF_HEADERS,
        data={"username": "  USER@EXAMPLE.COM ", "password": "secret12345"},
    )
    assert response.status_code == 200


def test_refresh_returns_new_access_token():
    user = _create_user()
    refresh_token, _ = _login()

    response = _post_refresh(refresh_token)

    assert response.status_code == 200
    body = response.json()
    assert body["token_type"] == "bearer"
    assert body["expires_in"] == 900
    assert "refresh_token" not in body
    assert "set-cookie" not in response.headers
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["pragma"] == "no-cache"

    access = _claims(body["access_token"])
    assert access["sub"] == user["id"]
    assert access["email"] == user["email"]
    assert access["is_admin"] is False
    assert access["type"] == "access"
    assert access["exp"] - access["iat"] == 900


def test_refresh_without_cookie_returns_401():
    _assert_refresh_unauthorized(_post_refresh(None))


def test_refresh_with_invalid_token_returns_401():
    _assert_refresh_unauthorized(_post_refresh("not-a-jwt"))


def test_refresh_without_csrf_header_returns_403():
    _create_user()
    refresh_token, _ = _login()

    response = _post_refresh(refresh_token, csrf_header=False)

    assert response.status_code == 403
    assert response.json() == {"detail": "Missing or invalid anti-CSRF header"}
    assert "set-cookie" not in response.headers


def test_refresh_with_wrong_csrf_header_returns_403():
    _create_user()
    refresh_token, _ = _login()
    client.cookies.clear()
    client.cookies.set("refresh_token", refresh_token)

    response = client.post(REFRESH_URL, headers={"X-Requested-With": "fetch"})

    assert response.status_code == 403


def test_refresh_accepts_case_insensitive_csrf_header():
    _create_user()
    refresh_token, _ = _login()
    client.cookies.clear()
    client.cookies.set("refresh_token", refresh_token)

    response = client.post(
        REFRESH_URL, headers={"x-requested-with": "XMLHttpRequest"}
    )

    assert response.status_code == 200


def test_refresh_with_alg_none_token_returns_401():
    _assert_refresh_unauthorized(_post_refresh(encode_alg_none()))


def test_refresh_with_access_token_returns_401():
    _create_user()
    _, access_token = _login()

    _assert_refresh_unauthorized(_post_refresh(access_token))


def test_refresh_with_expired_token_returns_401():
    user = _create_user()
    expired = _encode_refresh(user["id"], expires_in=-1)

    _assert_refresh_unauthorized(_post_refresh(expired))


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
def test_refresh_with_invalid_issuer_or_audience_returns_401(issuer, audience):
    user = _create_user()
    token = _encode_refresh(user["id"], issuer=issuer, audience=audience)

    _assert_refresh_unauthorized(_post_refresh(token))


def test_refresh_with_unknown_user_returns_401():
    unknown = _encode_refresh(str(uuid4()))

    _assert_refresh_unauthorized(_post_refresh(unknown))


def test_refresh_with_malformed_subject_returns_401():
    _assert_refresh_unauthorized(_post_refresh(_encode_refresh("not-a-uuid")))


def test_refresh_inactive_user_returns_401():
    user = _create_user()
    refresh_token, _ = _login()

    response = client.patch(
        f"/api/v1/user/{user['id']}",
        json={"is_active": False},
        headers=AUTH,
    )
    assert response.status_code == 200

    _assert_refresh_unauthorized(_post_refresh(refresh_token))


def test_refresh_uses_current_user_state():
    user = _create_user()
    refresh_token, _ = _login()

    response = client.patch(
        f"/api/v1/user/{user['id']}",
        json={"email": "changed@example.com"},
        headers=AUTH,
    )
    assert response.status_code == 200

    response = _post_refresh(refresh_token)

    assert response.status_code == 200
    assert _claims(response.json()["access_token"])["email"] == (
        "changed@example.com"
    )


def test_refresh_does_not_require_service_token():
    _create_user()
    refresh_token, _ = _login()

    response = _post_refresh(refresh_token)

    assert response.status_code == 200


def test_login_returns_429_on_eleventh_attempt(rate_limiter_enabled):
    _create_user()

    for _ in range(10):
        response = client.post(
            LOGIN_URL,
            json={"email": "user@example.com", "password": "wrong"},
        )
        assert response.status_code == 401

    response = client.post(
        LOGIN_URL,
        json={"email": "user@example.com", "password": "wrong"},
    )

    assert response.status_code == 429
    assert response.headers["Retry-After"].isdigit()


def test_malformed_login_bodies_count_toward_limit(rate_limiter_enabled):
    malformed = {"email": "not-an-email", "password": "x"}

    for _ in range(10):
        response = client.post(LOGIN_URL, json=malformed)
        assert response.status_code == 422

    response = client.post(LOGIN_URL, json=malformed)

    assert response.status_code == 429
    assert response.headers["Retry-After"].isdigit()


def test_login_and_token_share_the_same_limit(rate_limiter_enabled):
    _create_user()

    for _ in range(5):
        response = client.post(
            LOGIN_URL,
            json={"email": "user@example.com", "password": "wrong"},
        )
        assert response.status_code == 401

    for _ in range(5):
        response = client.post(
            TOKEN_URL,
            headers=CSRF_HEADERS,
            data={"username": "user@example.com", "password": "wrong"},
        )
        assert response.status_code == 401

    response = client.post(
        TOKEN_URL,
        headers=CSRF_HEADERS,
        data={"username": "user@example.com", "password": "wrong"},
    )

    assert response.status_code == 429


def test_logout_clears_refresh_cookie():
    user = _create_user()
    client.cookies.clear()

    login = client.post(
        LOGIN_URL,
        json={"email": user["email"], "password": "secret12345"},
    )
    assert login.status_code == 200
    assert client.cookies.get("refresh_token")

    response = client.post(LOGOUT_URL, headers=CSRF_HEADERS)

    assert response.status_code == 204
    assert response.content == b""
    cookie = _refresh_cookie(response)
    assert cookie.value == ""
    assert cookie["path"] == "/api/v1/auth"
    assert cookie["max-age"] == "0" or cookie["expires"]
    assert "refresh_token" not in client.cookies


def test_logout_revokes_refresh_token(fake_redis):
    _create_user()
    refresh_token, _ = _login()
    jti = _claims(refresh_token)["jti"]
    client.cookies.set("refresh_token", refresh_token)

    response = client.post(LOGOUT_URL, headers=CSRF_HEADERS)

    assert response.status_code == 204
    assert fake_redis.get(f"refresh:revoked:{jti}") == "1"
    assert 'refresh_token=""' in response.headers["set-cookie"]


def test_refresh_rejects_revoked_token(fake_redis):
    _create_user()
    refresh_token, _ = _login()
    client.cookies.set("refresh_token", refresh_token)
    client.post(LOGOUT_URL, headers=CSRF_HEADERS)

    _assert_refresh_unauthorized(_post_refresh(refresh_token))


def test_refresh_accepts_non_revoked_token(fake_redis):
    _create_user()
    refresh_token, _ = _login()

    assert _post_refresh(refresh_token).status_code == 200


def test_logout_without_cookie_is_idempotent(fake_redis):
    client.cookies.clear()

    response = client.post(LOGOUT_URL, headers=CSRF_HEADERS)

    assert response.status_code == 204
    assert fake_redis.keys("refresh:revoked:*") == []


def test_logout_with_invalid_cookie_still_clears(fake_redis):
    client.cookies.set("refresh_token", "not-a-jwt")

    response = client.post(LOGOUT_URL, headers=CSRF_HEADERS)

    assert response.status_code == 204
    assert 'refresh_token=""' in response.headers["set-cookie"]
    assert fake_redis.keys("refresh:revoked:*") == []


def test_logout_without_csrf_header_returns_403():
    response = client.post(LOGOUT_URL)

    assert response.status_code == 403
    assert response.json() == {"detail": "Missing or invalid anti-CSRF header"}


def test_logout_with_csrf_header_returns_204():
    _create_user()
    _login()

    response = client.post(LOGOUT_URL, headers=CSRF_HEADERS)

    assert response.status_code == 204


def test_refresh_fails_closed_when_redis_is_unavailable(
    fake_redis, monkeypatch, caplog
):
    from linx_shared.auth_revocation import get_auth_metric

    _create_user()
    refresh_token, _ = _login()

    def unavailable(*args, **kwargs):
        raise RedisError("redis down")

    monkeypatch.setattr(fake_redis, "exists", unavailable)

    with caplog.at_level("INFO"):
        response = _post_refresh(refresh_token)

    assert response.status_code == 503
    assert response.json() == {"detail": "auth.refresh_revocation_unavailable"}
    assert "auth.refresh_revocation_unavailable" in caplog.text
    assert get_auth_metric("auth.refresh_fail_open") == 0


def test_refresh_fail_open_flag_is_explicit_and_audited(
    db_connection, fake_redis, monkeypatch, caplog
):
    from linx_shared.auth_revocation import (
        get_auth_metric,
        reset_auth_metrics,
    )
    from linx_shared.models.tenant import Tenant
    from linx_shared.models.tenant_user import TenantUser

    reset_auth_metrics()
    monkeypatch.setattr(settings, "auth_refresh_fail_open", True)
    user = _create_user()
    tenant_id = uuid4()
    session = Session(
        bind=db_connection, join_transaction_mode="create_savepoint"
    )
    try:
        session.add(
            Tenant(id=tenant_id, name="Fail Open Tenant", description="")
        )
        session.add(
            TenantUser(
                tenant_id=tenant_id,
                user_id=UUID(user["id"]),
                is_admin=False,
            )
        )
        session.commit()
    finally:
        session.close()
    refresh_token, _ = _login()

    def unavailable(*args, **kwargs):
        raise RedisError("redis down")

    monkeypatch.setattr(fake_redis, "exists", unavailable)
    monkeypatch.setattr(fake_redis, "get", unavailable)

    with caplog.at_level("WARNING"):
        response = _post_refresh(refresh_token)

    assert response.status_code == 200
    assert "auth.refresh_fail_open" in caplog.text
    assert "auth.revocation_fail_open" in caplog.text
    assert get_auth_metric("auth.refresh_fail_open") == 1
    assert get_auth_metric("auth.revocation_fail_open") >= 1


def test_logout_with_redis_unavailable_returns_503_and_keeps_cookie(
    fake_redis, monkeypatch, caplog
):
    _create_user()
    refresh_token, _ = _login()
    client.cookies.set("refresh_token", refresh_token)

    def unavailable(*args, **kwargs):
        raise RedisError("redis down")

    monkeypatch.setattr(fake_redis, "setex", unavailable)

    with caplog.at_level("ERROR"):
        response = client.post(LOGOUT_URL, headers=CSRF_HEADERS)

    assert response.status_code == 503
    assert response.json() == {"detail": "auth.logout_revocation_unavailable"}
    assert "set-cookie" not in response.headers
    assert client.cookies.get("refresh_token") == refresh_token
    assert "auth.logout_revocation_unavailable" in caplog.text


def test_login_access_and_refresh_share_sid():
    _create_user()
    response = client.post(
        LOGIN_URL,
        json={"email": "user@example.com", "password": "secret12345"},
    )
    assert response.status_code == 200
    access = _claims(response.json()["access_token"])
    refresh = _claims(response.cookies["refresh_token"])
    assert access["sid"]
    assert access["sid"] == refresh["sid"]
    assert UUID(refresh["sid"]).version == 4
    assert access["ver"] == 0
    assert refresh["ver"] == 0


def test_refresh_preserves_sid():
    _create_user()
    refresh_token, _ = _login()
    sid = _claims(refresh_token)["sid"]

    response = _post_refresh(refresh_token)

    assert response.status_code == 200
    assert _claims(response.json()["access_token"])["sid"] == sid


def test_logout_revokes_refresh_jti_and_access_sid(fake_redis):
    _create_user()
    refresh_token, access_token = _login()
    jti = _claims(refresh_token)["jti"]
    sid = _claims(refresh_token)["sid"]
    client.cookies.set("refresh_token", refresh_token)

    response = client.post(LOGOUT_URL, headers=CSRF_HEADERS)

    assert response.status_code == 204
    assert fake_redis.get(f"refresh:revoked:{jti}") == "1"
    assert fake_redis.get(f"auth:sid:revoked:{sid}") == "1"
    assert fake_redis.ttl(f"auth:sid:revoked:{sid}") > 0
    me = client.get(
        "/api/v1/me",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert me.status_code == 401


def test_logout_does_not_affect_other_device_sessions(fake_redis):
    _create_user()
    refresh_one, access_one = _login()
    refresh_two, access_two = _login()
    client.cookies.set("refresh_token", refresh_one)

    assert client.post(LOGOUT_URL, headers=CSRF_HEADERS).status_code == 204

    assert (
        client.get(
            "/api/v1/me",
            headers={"Authorization": f"Bearer {access_one}"},
        ).status_code
        == 401
    )
    assert (
        client.get(
            "/api/v1/me",
            headers={"Authorization": f"Bearer {access_two}"},
        ).status_code
        == 200
    )
    assert _post_refresh(refresh_two).status_code == 200


def test_deactivation_bumps_global_version_and_revokes_tokens(
    db_connection, fake_redis
):
    user = _create_user()
    refresh_token, access_token = _login()

    response = client.delete(f"/api/v1/user/{user['id']}", headers=AUTH)

    assert response.status_code == 204
    version = db_connection.execute(
        text('SELECT token_version FROM "user" WHERE id = :id'),
        {"id": user["id"]},
    ).scalar_one()
    assert version == 1
    assert fake_redis.get(f"auth:ver:{user['id']}") == "1"
    assert (
        client.get(
            "/api/v1/me",
            headers={"Authorization": f"Bearer {access_token}"},
        ).status_code
        == 401
    )
    _assert_refresh_unauthorized(_post_refresh(refresh_token))


def test_legacy_access_token_without_ver_is_version_zero():
    user = _create_user()
    now = int(datetime.now(timezone.utc).timestamp())
    legacy = jwt.encode(
        {
            "sub": user["id"],
            "email": user["email"],
            "is_admin": False,
            "type": "access",
            "iss": JWT_ISSUER,
            "aud": "linx-platform",
            "iat": now,
            "exp": now + 60,
        },
        settings.jwt_private_key,
        algorithm="RS256",
    )
    headers = {"Authorization": f"Bearer {legacy}"}
    assert client.get("/api/v1/me", headers=headers).status_code == 200

    response = client.patch(
        f"/api/v1/user/{user['id']}",
        json={"role": "admin"},
        headers=AUTH,
    )
    assert response.status_code == 200
    assert client.get("/api/v1/me", headers=headers).status_code == 401


def test_legacy_refresh_without_ver_accepted_until_bump():
    user = _create_user()
    legacy = _encode_refresh(user["id"])
    assert _post_refresh(legacy).status_code == 200

    response = client.patch(
        f"/api/v1/user/{user['id']}",
        json={"role": "admin"},
        headers=AUTH,
    )
    assert response.status_code == 200
    _assert_refresh_unauthorized(_post_refresh(legacy))


def test_protected_route_fails_closed_when_sid_check_redis_down(
    fake_redis, monkeypatch, caplog
):
    _create_user()
    _, access_token = _login()

    def unavailable(*args, **kwargs):
        raise RedisError("redis down")

    monkeypatch.setattr(fake_redis, "exists", unavailable)

    with caplog.at_level("ERROR"):
        response = client.get(
            "/api/v1/me",
            headers={"Authorization": f"Bearer {access_token}"},
        )

    assert response.status_code == 503
    assert response.json() == {"detail": "auth.revocation_unavailable"}
    assert "auth.revocation_unavailable" in caplog.text


def test_protected_route_revocation_fail_open_is_explicit_and_audited(
    fake_redis, monkeypatch, caplog
):
    from linx_shared.auth_revocation import (
        get_auth_metric,
        reset_auth_metrics,
    )

    reset_auth_metrics()
    monkeypatch.setattr(settings, "auth_revocation_fail_open", True)
    _create_user()
    _, access_token = _login()

    def unavailable(*args, **kwargs):
        raise RedisError("redis down")

    monkeypatch.setattr(fake_redis, "exists", unavailable)

    with caplog.at_level("WARNING"):
        response = client.get(
            "/api/v1/me",
            headers={"Authorization": f"Bearer {access_token}"},
        )

    assert response.status_code == 200
    assert "auth.revocation_fail_open" in caplog.text
    assert get_auth_metric("auth.revocation_fail_open") == 1


def test_user_commit_failure_restores_previous_user_version_in_redis(
    db_connection, fake_redis, monkeypatch
):
    from sqlalchemy.orm import Session

    user = _create_user()
    key = f"auth:ver:{user['id']}"
    fake_redis.setex(key, 60, "3")

    def fail_commit(self):
        raise RuntimeError("commit down")

    monkeypatch.setattr(Session, "commit", fail_commit)
    with pytest.raises(RuntimeError):
        client.delete(f"/api/v1/user/{user['id']}", headers=AUTH)

    assert fake_redis.get(key) == "3"
    version = db_connection.execute(
        text('SELECT token_version FROM "user" WHERE id = :id'),
        {"id": user["id"]},
    ).scalar_one()
    assert version == 0


def test_user_update_redis_failure_returns_503_before_db_mutation(
    db_connection, fake_redis, monkeypatch
):
    user = _create_user()

    def unavailable(*args, **kwargs):
        raise RedisError("redis down")

    monkeypatch.setattr(fake_redis, "set", unavailable)
    response = client.patch(
        f"/api/v1/user/{user['id']}",
        json={"role": "admin"},
        headers=AUTH,
    )

    assert response.status_code == 503
    assert response.json() == {"detail": "auth.version_unavailable"}
    assert fake_redis.get(f"auth:ver:{user['id']}") is None
    row = db_connection.execute(
        text('SELECT token_version, is_admin FROM "user" WHERE id = :id'),
        {"id": user["id"]},
    ).one()
    assert row.token_version == 0
    assert row.is_admin is False


def test_user_delete_redis_failure_returns_503_before_db_mutation(
    db_connection, fake_redis, monkeypatch
):
    user = _create_user()

    def unavailable(*args, **kwargs):
        raise RedisError("redis down")

    monkeypatch.setattr(fake_redis, "set", unavailable)
    response = client.delete(f"/api/v1/user/{user['id']}", headers=AUTH)

    assert response.status_code == 503
    assert response.json() == {"detail": "auth.version_unavailable"}
    row = db_connection.execute(
        text('SELECT token_version, is_active FROM "user" WHERE id = :id'),
        {"id": user["id"]},
    ).one()
    assert row.token_version == 0
    assert row.is_active is True
