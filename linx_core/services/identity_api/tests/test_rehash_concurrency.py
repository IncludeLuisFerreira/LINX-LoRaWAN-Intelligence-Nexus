"""Regressão: rehash não pode sobrescrever senha alterada em paralelo."""

from uuid import UUID, uuid4

from argon2 import PasswordHasher
from fastapi.testclient import TestClient
from linx_shared.db.base import engine
from linx_shared.models.user import User
from sqlalchemy import delete, select, update

from identity_api.main import app
from identity_api.routes import auth as auth_routes
from tests.auth import AUTH

client = TestClient(app)
admin_client = TestClient(app, headers=AUTH)
LOGIN_URL = "/api/v1/auth/login"
USER_URL = "/api/v1/user"
WEAK_HASHER = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)


def test_login_does_not_overwrite_concurrent_password_change(monkeypatch):
    email = f"race-{uuid4()}@example.com"
    weak_hash = WEAK_HASHER.hash("secret12345")
    concurrent_hash = WEAK_HASHER.hash("new-password")
    user_id: UUID | None = None

    try:
        response = admin_client.post(
            USER_URL,
            json={"email": email, "password": "secret12345"},
        )
        assert response.status_code == 201
        user_id = UUID(response.json()["id"])

        with engine.begin() as connection:
            connection.execute(
                update(User)
                .where(User.id == user_id)
                .values(password_hash=weak_hash)
            )

        original_hash_password = auth_routes.hash_password

        def racing_hash_password(password: str) -> str:
            # Simula outro processo trocando a senha entre a verificação e o
            # rehash, já commitado em outra conexão.
            with engine.begin() as connection:
                connection.execute(
                    update(User)
                    .where(User.id == user_id)
                    .values(password_hash=concurrent_hash)
                )
            return original_hash_password(password)

        monkeypatch.setattr(auth_routes, "hash_password", racing_hash_password)

        response = client.post(
            LOGIN_URL,
            json={"email": email, "password": "secret12345"},
        )

        assert response.status_code == 200
        with engine.connect() as connection:
            stored = connection.execute(
                select(User.password_hash).where(User.id == user_id)
            ).scalar_one()
        assert stored == concurrent_hash
    finally:
        if user_id is not None:
            with engine.begin() as connection:
                connection.execute(delete(User).where(User.id == user_id))
