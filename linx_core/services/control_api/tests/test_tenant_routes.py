from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from time import sleep
from uuid import uuid4

import jwt
import pytest
from fastapi import HTTPException, Response
from fastapi.testclient import TestClient
from linx_shared.auth import ACCESS_TOKEN_AUDIENCE, JWT_ISSUER
from linx_shared.core.exceptions import ExternalServiceError
from linx_shared.models.tenant import Tenant
from linx_shared.models.tenant_user import TenantUser
from linx_shared.models.user import User
from linx_shared.schemas.tenant import TenantCreate
from sqlalchemy.exc import SQLAlchemyError

from control_api.dependencies import get_chirpstack_client
from control_api.main import app
from control_api.routes.tenant import create_tenant
from tests.fakes import FakeChirpStackClient

SERVICE_TOKEN = "test-service-token-0123456789abcdef"
client = TestClient(app, headers={"X-Service-Token": SERVICE_TOKEN})
anonymous_client = TestClient(app)


def _access_token(private_key: str, *, is_admin: bool) -> str:
    now = datetime.now(timezone.utc)
    return jwt.encode(
        {
            "sub": str(uuid4()),
            "type": "access",
            "is_admin": is_admin,
            "iss": JWT_ISSUER,
            "aud": ACCESS_TOKEN_AUDIENCE,
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=5)).timestamp()),
        },
        private_key,
        algorithm="RS256",
    )


@pytest.fixture(autouse=True)
def chirpstack() -> Generator[FakeChirpStackClient, None, None]:
    """Mocka o ChirpStack; o banco vem do db_session do conftest."""
    fake = FakeChirpStackClient()

    def override_chirpstack() -> FakeChirpStackClient:
        return fake

    app.dependency_overrides[get_chirpstack_client] = override_chirpstack
    yield fake
    app.dependency_overrides.pop(get_chirpstack_client, None)


@pytest.fixture(autouse=True)
def _db_context(db_session):
    yield


def test_create_tenant_returns_created_with_full_body():
    payload = {
        "name": "Tenant Teste",
        "description": "Descrição do teste",
    }
    response = client.post("/api/v1/tenant/", json=payload)

    assert response.status_code == 201
    data = response.json()
    assert data["name"] == "Tenant Teste"
    assert data["description"] == "Descrição do teste"
    assert data["id"] is not None
    assert data["created_at"] is not None
    assert data["updated_at"] is not None
    assert (
        response.headers["Location"]
        == f"http://testserver/api/v1/tenant/{data['id']}"
    )


def test_create_tenant_without_description_uses_empty_default():
    response = client.post("/api/v1/tenant/", json={"name": "Tenant ACME"})

    assert response.status_code == 201
    data = response.json()
    assert data["name"] == "Tenant ACME"
    assert data["description"] == ""
    assert data["id"] is not None


def test_created_at_is_generated_per_insert():
    first = client.post(
        "/api/v1/tenant/", json={"name": "Tenant Primeiro"}
    ).json()
    second = client.post(
        "/api/v1/tenant/", json={"name": "Tenant Segundo"}
    ).json()

    first_created = datetime.fromisoformat(first["created_at"])
    second_created = datetime.fromisoformat(second["created_at"])
    now = datetime.now(timezone.utc)

    assert first_created != second_created
    assert now - timedelta(minutes=5) <= first_created <= now
    assert now - timedelta(minutes=5) <= second_created <= now


def test_list_tenants_return_all_created_tenants():
    payload_one = {
        "name": "Tenant Lista Um",
        "description": "Descrição do primeiro tenant",
    }
    payload_two = {
        "name": "Tenant Lista Dois",
        "description": "Descrição do segundo tenant",
    }

    created_one = client.post("/api/v1/tenant/", json=payload_one).json()
    created_two = client.post("/api/v1/tenant/", json=payload_two).json()

    response = client.get("/api/v1/tenant")

    assert response.status_code == 200
    data = response.json()
    assert isinstance(data, list)
    assert len(data) >= 2

    tenants_by_id = {tenant["id"]: tenant for tenant in data}
    assert created_one["id"] in tenants_by_id
    assert created_two["id"] in tenants_by_id
    assert tenants_by_id[created_one["id"]]["name"] == "Tenant Lista Um"
    assert tenants_by_id[created_two["id"]]["name"] == "Tenant Lista Dois"


def test_get_tenant_return_tenant_desc():
    payload = {
        "name": "Tenant Teste",
        "description": "Descrição do teste",
    }
    data_post = client.post("/api/v1/tenant/", json=payload).json()

    response = client.get(f"/api/v1/tenant/{data_post['id']}")

    assert response.status_code == 200
    data = response.json()
    assert data["name"] == "Tenant Teste"
    assert data["description"] == "Descrição do teste"
    assert data["id"] is not None
    assert data["created_at"] is not None
    assert data["updated_at"] is not None


def test_get_non_existent_tenant_return_404():
    fake_id = uuid4()
    response = client.get(f"/api/v1/tenant/{fake_id}")

    assert response.status_code == 404
    assert response.json() == {"detail": "Tenant not found!"}


def test_patch_tenant_updates_updated_at():
    payload = {
        "name": "Tenant Teste",
        "description": "Descrição do teste",
    }
    response_post = client.post("/api/v1/tenant/", json=payload)

    assert response_post.status_code == 201
    data_post = response_post.json()
    updated_before = datetime.fromisoformat(data_post["updated_at"])

    payload_updated = {
        "name": "Tenant Updated",
        "description": "Descrição do Update teste",
    }

    sleep(0.01)
    response = client.patch(
        f"/api/v1/tenant/{data_post['id']}", json=payload_updated
    )

    assert response.status_code == 200
    data = response.json()
    assert data["name"] == "Tenant Updated"
    assert data["description"] == "Descrição do Update teste"
    assert data["id"] == data_post["id"]
    assert data["created_at"] == data_post["created_at"]

    updated_after = datetime.fromisoformat(data["updated_at"])
    assert updated_after > updated_before


def test_uppate_non_existent_tenant_return_404():
    payload_updated = {
        "name": "Tenant não existente Updated",
        "description": "Descrição do Update teste de um tenant não existente",
    }

    fake_id = uuid4()
    response = client.patch(f"/api/v1/tenant/{fake_id}", json=payload_updated)

    assert response.status_code == 404
    assert response.json() == {"detail": "Tenant not found!"}


def test_delete_tenant_return_successfully():
    payload = {
        "name": "Tenant Teste",
        "description": "Descrição do teste",
    }
    response_post = client.post("/api/v1/tenant/", json=payload)

    assert response_post.status_code == 201
    data_post = response_post.json()

    response = client.delete(f"/api/v1/tenant/{data_post['id']}")

    assert response.status_code == 204

    response_get = client.get(f"/api/v1/tenant/{data_post['id']}")

    assert response_get.status_code == 404


def test_delete_non_existent_tenant_return_404():
    fake_id = uuid4()
    response = client.delete(f"/api/v1/tenant/{fake_id}")

    assert response.status_code == 404
    assert response.json() == {"detail": "Tenant not found!"}


def test_create_tenant_provisions_in_chirpstack_and_uses_returned_id(
    chirpstack,
):
    response = client.post(
        "/api/v1/tenant/",
        json={"name": "Tenant Provisionado", "description": "desc"},
    )

    assert response.status_code == 201
    data = response.json()
    assert len(chirpstack.tenants) == 1
    created = chirpstack.tenants[0]
    assert created["name"] == "Tenant Provisionado"
    assert created["description"] == "desc"
    assert data["id"] == created["id"]


def test_update_tenant_propagates_to_chirpstack(chirpstack):
    created = client.post("/api/v1/tenant/", json={"name": "Tenant"}).json()

    response = client.patch(
        f"/api/v1/tenant/{created['id']}", json={"name": "Tenant Novo"}
    )

    assert response.status_code == 200
    assert chirpstack.updated_tenants == [(created["id"], "Tenant Novo", "")]


def test_delete_tenant_propagates_to_chirpstack(chirpstack):
    created = client.post("/api/v1/tenant/", json={"name": "Tenant"}).json()

    response = client.delete(f"/api/v1/tenant/{created['id']}")

    assert response.status_code == 204
    assert chirpstack.deleted_tenants == [created["id"]]


def test_create_tenant_chirpstack_failure_returns_502(chirpstack):
    chirpstack.tenant_error = ExternalServiceError(
        "chirpstack", "create_tenant", "boom"
    )

    response = client.post("/api/v1/tenant/", json={"name": "Tenant"})

    assert response.status_code == 502
    assert response.json() == {
        "detail": "Failed to create tenant in ChirpStack: boom"
    }


def test_update_tenant_chirpstack_failure_still_returns_200(chirpstack):
    created = client.post("/api/v1/tenant/", json={"name": "Tenant"}).json()
    chirpstack.tenant_error = ExternalServiceError(
        "chirpstack", "update_tenant", "boom"
    )

    response = client.patch(
        f"/api/v1/tenant/{created['id']}", json={"name": "Tenant Novo"}
    )

    assert response.status_code == 200
    assert response.json()["name"] == "Tenant Novo"


def test_delete_tenant_chirpstack_failure_returns_502(chirpstack):
    created = client.post("/api/v1/tenant/", json={"name": "Tenant"}).json()
    chirpstack.tenant_error = ExternalServiceError(
        "chirpstack", "delete_tenant", "boom"
    )

    response = client.delete(f"/api/v1/tenant/{created['id']}")

    assert response.status_code == 502
    assert response.json() == {
        "detail": "Failed to delete tenant in ChirpStack: boom"
    }
    assert client.get(f"/api/v1/tenant/{created['id']}").status_code == 200


def test_create_tenant_persist_failure_compensates_in_chirpstack(chirpstack):
    class _StubDb:
        def get(self, *args) -> None:
            return None

        def add(self, obj) -> None:
            return None

        def commit(self) -> None:
            raise SQLAlchemyError("boom")

        def rollback(self) -> None:
            return None

    payload = TenantCreate(name="Tenant", description="")

    with pytest.raises(HTTPException) as exc_info:
        create_tenant(
            payload=payload,
            request=None,
            response=Response(),
            db=_StubDb(),
            chirpstack=chirpstack,
            principal=None,
        )

    assert exc_info.value.status_code == 500
    assert chirpstack.deleted_tenants == [chirpstack.tenants[0]["id"]]


def test_provision_tenant_requires_service_token():
    response = anonymous_client.post(
        "/api/v1/tenant/provision",
        json={"user_id": str(uuid4()), "name": "Tenant"},
    )

    assert response.status_code == 401


def test_provision_tenant_rejects_wrong_service_token():
    response = anonymous_client.post(
        "/api/v1/tenant/provision",
        json={"user_id": str(uuid4()), "name": "Tenant"},
        headers={"X-Service-Token": "wrong-service-token"},
    )

    assert response.status_code == 401


def test_provision_tenant_returns_503_without_configured_service_token(
    monkeypatch,
):
    from control_api import auth as auth_module

    monkeypatch.setattr(auth_module.settings, "service_token", "")

    response = client.post(
        "/api/v1/tenant/provision",
        json={"user_id": str(uuid4()), "name": "Tenant"},
    )

    assert response.status_code == 503


@pytest.mark.parametrize("is_admin", [False, True])
def test_provision_tenant_rejects_user_jwt(jwt_private_key, is_admin):
    token = _access_token(jwt_private_key, is_admin=is_admin)

    response = anonymous_client.post(
        "/api/v1/tenant/provision",
        json={"user_id": str(uuid4()), "name": "Tenant"},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 401


def test_provision_tenant_creates_admin_membership(db_session, chirpstack):
    user = User(
        email=f"provision-{uuid4()}@example.com",
        password_hash="unused",
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)

    response = client.post(
        "/api/v1/tenant/provision",
        json={
            "user_id": str(user.id),
            "name": "Workspace Novo",
            "description": "Criado no signup",
        },
    )

    assert response.status_code == 201
    data = response.json()
    tenant = db_session.get(Tenant, data["id"])
    membership = db_session.get(TenantUser, (tenant.id, user.id))

    assert tenant is not None
    assert membership is not None
    assert membership.is_admin is True
    assert chirpstack.tenants[0]["name"] == "Workspace Novo"


def test_provision_tenant_accepts_name_at_100_chars(db_session, chirpstack):
    user = User(
        email=f"long-{uuid4()}@example.com",
        password_hash="unused",
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    name = "Workspace " + "a" * 90
    assert len(name) == 100

    response = client.post(
        "/api/v1/tenant/provision",
        json={"user_id": str(user.id), "name": name},
    )

    assert response.status_code == 201
    assert response.json()["name"] == name


def test_provision_tenant_rejects_name_over_100_chars(db_session, chirpstack):
    user = User(
        email=f"too-long-{uuid4()}@example.com",
        password_hash="unused",
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)

    response = client.post(
        "/api/v1/tenant/provision",
        json={"user_id": str(user.id), "name": "a" * 101},
    )

    assert response.status_code == 422
    assert chirpstack.tenants == []


def test_create_tenant_rejects_name_over_100_chars(chirpstack):
    response = client.post("/api/v1/tenant/", json={"name": "a" * 101})

    assert response.status_code == 422
    assert chirpstack.tenants == []


def test_patch_tenant_accepts_name_longer_than_50(chirpstack):
    name = "Workspace " + "a" * 64
    assert 50 < len(name) <= 100
    created = client.post("/api/v1/tenant/", json={"name": name}).json()

    response = client.patch(
        f"/api/v1/tenant/{created['id']}",
        json={"name": "W" * 100},
    )

    assert response.status_code == 200
    assert response.json()["name"] == "W" * 100


def test_provision_tenant_missing_user_returns_404(chirpstack):
    response = client.post(
        "/api/v1/tenant/provision",
        json={"user_id": str(uuid4()), "name": "Tenant"},
    )

    assert response.status_code == 404
    assert chirpstack.tenants == []


def test_provision_tenant_is_idempotent_for_same_user(db_session, chirpstack):
    user = User(
        email=f"provision-idem-{uuid4()}@example.com",
        password_hash="unused",
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    payload = {"user_id": str(user.id), "name": "Workspace"}

    first = client.post("/api/v1/tenant/provision", json=payload)
    second = client.post("/api/v1/tenant/provision", json=payload)

    assert first.status_code == 201
    assert second.status_code == 200
    assert second.json()["id"] == first.json()["id"]
    assert len(chirpstack.tenants) == 1
