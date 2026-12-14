from fastapi.testclient import TestClient
from linx_shared.models.user import User

from identity_api.main import app
from identity_api.security import create_access_token, hash_password

client = TestClient(app)
BASE = "/api/v1/me"


def _user(db_session, email: str = "me@example.com") -> User:
    user = User(
        email=email,
        password_hash=hash_password("secret12345"),
        is_admin=False,
        is_active=True,
        email_verified=True,
        note="",
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    return user


def _headers(user: User) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(user)}"}


def test_me_requires_auth():
    assert client.get(BASE).status_code == 401
    assert client.patch(BASE, json={"note": "x"}).status_code == 401


def test_get_me_returns_current_user(db_session):
    user = _user(db_session)

    response = client.get(BASE, headers=_headers(user))

    assert response.status_code == 200
    body = response.json()
    assert body["id"] == str(user.id)
    assert body["email"] == "me@example.com"


def test_patch_me_updates_email_note_and_password(db_session):
    user = _user(db_session)
    previous_hash = user.password_hash

    response = client.patch(
        BASE,
        headers=_headers(user),
        json={
            "email": "novo@example.com",
            "note": "Apelido novo",
            "password": "newsecret123",
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["email"] == "novo@example.com"
    assert body["note"] == "Apelido novo"

    db_session.expire_all()
    refreshed = db_session.get(User, user.id)
    assert refreshed is not None
    assert refreshed.password_hash != previous_hash


def test_patch_me_ignores_privileged_fields(db_session):
    user = _user(db_session)

    response = client.patch(
        BASE,
        headers=_headers(user),
        json={"is_active": False},
    )

    assert response.status_code == 200
    assert response.json()["is_active"] is True
