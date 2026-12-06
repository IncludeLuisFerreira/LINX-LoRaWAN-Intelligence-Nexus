from collections.abc import Generator
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from linx_shared.core.config import settings as shared_settings
from linx_shared.db.base import engine, get_db
from sqlalchemy.orm import Session

from identity_api.main import app
from tests.auth import AUTH

client = TestClient(app)
auth_client = TestClient(app, headers=AUTH)


@pytest.fixture(autouse=True)
def db_session() -> Generator[None, None, None]:
    """Isola cada teste em uma transação revertida."""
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
    yield
    app.dependency_overrides.pop(get_db, None)
    transaction.rollback()
    connection.close()


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("post", "/api/v1/user"),
        ("get", "/api/v1/user"),
        ("get", "/api/v1/user/{user_id}"),
        ("patch", "/api/v1/user/{user_id}"),
        ("delete", "/api/v1/user/{user_id}"),
    ],
)
def test_protected_route_without_token_returns_401(method, path):
    url = path.format(user_id=uuid4())
    kwargs: dict = {}
    if method in {"post", "patch"}:
        kwargs["json"] = {}

    response = getattr(client, method)(url, **kwargs)

    assert response.status_code == 401
    assert response.json() == {"detail": "Could not validate credentials"}


def test_protected_route_with_unconfigured_token_returns_503(monkeypatch):
    monkeypatch.setattr(shared_settings, "service_token", "")

    response = auth_client.get("/api/v1/user")

    assert response.status_code == 503


def test_user_list_with_service_token_returns_200():
    response = auth_client.get("/api/v1/user")

    assert response.status_code == 200
    assert isinstance(response.json(), list)


def test_health_stays_public():
    response = client.get("/health")

    assert response.status_code == 200
