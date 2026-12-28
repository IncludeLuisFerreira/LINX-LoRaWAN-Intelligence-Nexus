from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from time import sleep
from types import SimpleNamespace
from uuid import UUID, uuid4

import grpc
import jwt
import pytest
from fastapi import HTTPException, Response
from fastapi.testclient import TestClient
from linx_shared.auth import ACCESS_TOKEN_AUDIENCE, JWT_ISSUER
from linx_shared.clients.docker_provisioner import ProvisionerClientError
from linx_shared.core.exceptions import ExternalServiceError
from linx_shared.core.mqtt import derive_mqtt_tenant_password
from linx_shared.core.rabbitmq import (
    derive_tenant_password,
    tenant_namespace_regex,
    tenant_user,
)
from linx_shared.models.job import Job
from linx_shared.schemas.application import ApplicationCreate
from sqlalchemy.exc import SQLAlchemyError

from control_api.config import settings
from control_api.dependencies import (
    get_chirpstack_client,
    get_docker_provisioner_client,
)
from control_api.main import app
from control_api.routes.application import create_application
from tests.fakes import FakeChirpStackClient, FakeProvisionerClient

SERVICE_TOKEN = "test-service-token-0123456789abcdef"
client = TestClient(app, headers={"X-Service-Token": SERVICE_TOKEN})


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
def provisioner() -> Generator[FakeProvisionerClient, None, None]:
    fake = FakeProvisionerClient()

    def override() -> FakeProvisionerClient:
        return fake

    app.dependency_overrides[get_docker_provisioner_client] = override
    yield fake
    app.dependency_overrides.pop(get_docker_provisioner_client, None)


_test_db = None


@pytest.fixture(autouse=True)
def _db_context(db_session):
    global _test_db
    _test_db = db_session
    yield
    _test_db = None


def _create_tenant(name: str = "Tenant Teste") -> str:
    from linx_shared.models.tenant import Tenant

    assert _test_db is not None
    tenant = Tenant(name=name, description="")
    _test_db.add(tenant)
    _test_db.commit()
    _test_db.refresh(tenant)
    return str(tenant.id)


def _jwt_headers(
    jwt_private_key: str,
    tenant_id: str,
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


def _applications_url(tenant_id: str) -> str:
    return f"/api/v1/tenant/{tenant_id}/applications"


def _complete_provisioning_job(db_session, app_id: str) -> None:
    """Finaliza o job automático para permitir o delete da aplicação."""
    job = db_session.query(Job).filter(Job.subject_id == UUID(app_id)).one()
    job.status = "succeeded"
    db_session.commit()


def _delete_application(db_session, tenant_id: str, app_id: str):
    _complete_provisioning_job(db_session, app_id)
    return client.delete(f"{_applications_url(tenant_id)}/{app_id}")


def test_create_application_returns_created_with_full_body():
    tenant_id = _create_tenant()
    payload = {"name": "Fazenda", "description": "App do teste"}

    response = client.post(_applications_url(tenant_id), json=payload)

    assert response.status_code == 201
    data = response.json()
    assert data["name"] == "Fazenda"
    assert data["description"] == "App do teste"
    assert data["id"] is not None
    assert data["created_at"] is not None
    assert data["updated_at"] is not None
    assert response.headers["Location"] == (
        f"/api/v1/tenant/{tenant_id}/applications/{data['id']}"
    )


def test_create_application_without_description_uses_empty_default():
    tenant_id = _create_tenant()

    response = client.post(
        _applications_url(tenant_id), json={"name": "Fazenda"}
    )

    assert response.status_code == 201
    data = response.json()
    assert data["name"] == "Fazenda"
    assert data["description"] == ""
    assert data["id"] is not None


def test_create_application_in_non_existent_tenant_returns_404():
    fake_id = uuid4()

    response = client.post(
        _applications_url(str(fake_id)), json={"name": "Fazenda"}
    )

    assert response.status_code == 404
    assert response.json() == {"detail": "Tenant not found!"}


def test_list_applications_returns_only_apps_of_tenant():
    tenant_one = _create_tenant("Tenant Um")
    tenant_two = _create_tenant("Tenant Dois")

    app_one = client.post(
        _applications_url(tenant_one), json={"name": "App Um"}
    ).json()
    app_two = client.post(
        _applications_url(tenant_one), json={"name": "App Dois"}
    ).json()
    client.post(
        _applications_url(tenant_two), json={"name": "App Outro Tenant"}
    )

    response = client.get(_applications_url(tenant_one))

    assert response.status_code == 200
    data = response.json()
    assert isinstance(data, list)
    apps_by_id = {app["id"]: app for app in data}
    assert app_one["id"] in apps_by_id
    assert app_two["id"] in apps_by_id
    assert len(data) == 2


def test_list_applications_paginates_with_skip_and_limit():
    tenant_id = _create_tenant()
    created = [
        client.post(
            _applications_url(tenant_id), json={"name": f"App {index}"}
        ).json()
        for index in range(3)
    ]

    first_page = client.get(
        _applications_url(tenant_id), params={"skip": 0, "limit": 2}
    )
    second_page = client.get(
        _applications_url(tenant_id), params={"skip": 2, "limit": 2}
    )

    assert first_page.status_code == 200
    assert second_page.status_code == 200
    first_ids = {app["id"] for app in first_page.json()}
    second_ids = {app["id"] for app in second_page.json()}
    assert len(first_ids) == 2
    assert len(second_ids) == 1
    assert first_ids.isdisjoint(second_ids)
    assert first_ids | second_ids == {app["id"] for app in created}


@pytest.mark.parametrize(
    "params",
    [
        {"skip": -1},
        {"limit": 0},
        {"limit": 101},
    ],
)
def test_list_applications_rejects_invalid_pagination(params):
    tenant_id = _create_tenant()

    response = client.get(_applications_url(tenant_id), params=params)

    assert response.status_code == 422


def test_list_applications_in_non_existent_tenant_returns_404():
    fake_id = uuid4()

    response = client.get(_applications_url(str(fake_id)))

    assert response.status_code == 404
    assert response.json() == {"detail": "Tenant not found!"}


def test_get_application_returns_application():
    tenant_id = _create_tenant()
    created = client.post(
        _applications_url(tenant_id), json={"name": "Fazenda"}
    ).json()

    response = client.get(f"{_applications_url(tenant_id)}/{created['id']}")

    assert response.status_code == 200
    data = response.json()
    assert data["name"] == "Fazenda"
    assert data["id"] == created["id"]
    assert data["created_at"] is not None
    assert data["updated_at"] is not None


def test_get_non_existent_application_returns_404():
    tenant_id = _create_tenant()
    fake_id = uuid4()

    response = client.get(f"{_applications_url(tenant_id)}/{fake_id}")

    assert response.status_code == 404
    assert response.json() == {"detail": "Application not found!"}


def test_get_application_in_non_existent_tenant_returns_404():
    fake_id = uuid4()

    response = client.get(f"{_applications_url(str(fake_id))}/{fake_id}")

    assert response.status_code == 404
    assert response.json() == {"detail": "Tenant not found!"}


def test_get_application_of_another_tenant_returns_404():
    tenant_one = _create_tenant("Tenant Um")
    tenant_two = _create_tenant("Tenant Dois")

    created = client.post(
        _applications_url(tenant_one), json={"name": "Fazenda"}
    ).json()

    response = client.get(f"{_applications_url(tenant_two)}/{created['id']}")

    assert response.status_code == 404
    assert response.json() == {"detail": "Application not found!"}


def test_patch_application_updates_updated_at():
    tenant_id = _create_tenant()
    created = client.post(
        _applications_url(tenant_id), json={"name": "Fazenda"}
    ).json()
    updated_before = datetime.fromisoformat(created["updated_at"])

    payload = {"name": "Fazenda Updated"}

    sleep(0.01)
    response = client.patch(
        f"{_applications_url(tenant_id)}/{created['id']}", json=payload
    )

    assert response.status_code == 200
    data = response.json()
    assert data["name"] == "Fazenda Updated"
    assert data["description"] == ""
    assert data["id"] == created["id"]
    assert data["created_at"] == created["created_at"]

    updated_after = datetime.fromisoformat(data["updated_at"])
    assert updated_after > updated_before


def test_patch_non_existent_application_returns_404():
    tenant_id = _create_tenant()
    fake_id = uuid4()

    response = client.patch(
        f"{_applications_url(tenant_id)}/{fake_id}",
        json={"name": "Fazenda Updated"},
    )

    assert response.status_code == 404
    assert response.json() == {"detail": "Application not found!"}


def test_patch_application_in_non_existent_tenant_returns_404():
    fake_id = uuid4()

    response = client.patch(
        f"{_applications_url(str(fake_id))}/{fake_id}",
        json={"name": "Fazenda Updated"},
    )

    assert response.status_code == 404
    assert response.json() == {"detail": "Tenant not found!"}


def test_delete_application_removes_it(db_session):
    tenant_id = _create_tenant()
    created = client.post(
        _applications_url(tenant_id), json={"name": "Fazenda"}
    ).json()

    response = _delete_application(db_session, tenant_id, created["id"])

    assert response.status_code == 204

    response_get = client.get(
        f"{_applications_url(tenant_id)}/{created['id']}"
    )

    assert response_get.status_code == 404


def test_delete_non_existent_application_returns_404():
    tenant_id = _create_tenant()
    fake_id = uuid4()

    response = client.delete(f"{_applications_url(tenant_id)}/{fake_id}")

    assert response.status_code == 404
    assert response.json() == {"detail": "Application not found!"}


def test_delete_application_in_non_existent_tenant_returns_404():
    fake_id = uuid4()

    response = client.delete(f"{_applications_url(str(fake_id))}/{fake_id}")

    assert response.status_code == 404
    assert response.json() == {"detail": "Tenant not found!"}


def test_create_application_provisions_in_chirpstack_and_uses_returned_id(
    chirpstack,
):
    tenant_id = _create_tenant()

    response = client.post(
        _applications_url(tenant_id),
        json={"name": "Fazenda", "description": "desc"},
    )

    assert response.status_code == 201
    data = response.json()
    assert len(chirpstack.applications) == 1
    created = chirpstack.applications[0]
    assert created["tenant_id"] == tenant_id
    assert created["name"] == "Fazenda"
    assert created["description"] == "desc"
    assert data["id"] == created["id"]


def test_update_application_propagates_to_chirpstack(chirpstack):
    tenant_id = _create_tenant()
    created = client.post(
        _applications_url(tenant_id), json={"name": "Fazenda"}
    ).json()

    response = client.patch(
        f"{_applications_url(tenant_id)}/{created['id']}",
        json={"name": "Fazenda Nova"},
    )

    assert response.status_code == 200
    assert chirpstack.updated_applications == [
        (created["id"], "Fazenda Nova", "")
    ]


def test_delete_application_propagates_to_chirpstack(chirpstack, db_session):
    tenant_id = _create_tenant()
    created = client.post(
        _applications_url(tenant_id), json={"name": "Fazenda"}
    ).json()

    response = _delete_application(db_session, tenant_id, created["id"])

    assert response.status_code == 204
    assert chirpstack.deleted_applications == [created["id"]]


def test_create_application_chirpstack_failure_returns_502(chirpstack):
    tenant_id = _create_tenant()
    chirpstack.application_error = ExternalServiceError(
        "chirpstack", "create_application", "boom"
    )

    response = client.post(
        _applications_url(tenant_id), json={"name": "Fazenda"}
    )

    assert response.status_code == 502
    assert response.json() == {
        "detail": "Failed to create application in ChirpStack: boom"
    }


def test_update_application_chirpstack_failure_still_returns_200(chirpstack):
    tenant_id = _create_tenant()
    created = client.post(
        _applications_url(tenant_id), json={"name": "Fazenda"}
    ).json()
    chirpstack.application_error = ExternalServiceError(
        "chirpstack", "update_application", "boom"
    )

    response = client.patch(
        f"{_applications_url(tenant_id)}/{created['id']}",
        json={"name": "Fazenda Nova"},
    )

    assert response.status_code == 200
    assert response.json()["name"] == "Fazenda Nova"


def test_delete_application_chirpstack_failure_returns_502(
    chirpstack, db_session
):
    tenant_id = _create_tenant()
    created = client.post(
        _applications_url(tenant_id), json={"name": "Fazenda"}
    ).json()
    chirpstack.application_error = ExternalServiceError(
        "chirpstack", "delete_application", "boom"
    )

    response = _delete_application(db_session, tenant_id, created["id"])

    assert response.status_code == 502
    assert response.json() == {
        "detail": "Failed to delete application in ChirpStack: boom"
    }
    assert (
        client.get(
            f"{_applications_url(tenant_id)}/{created['id']}"
        ).status_code
        == 200
    )


def test_create_application_persist_failure_compensates_in_chirpstack(
    chirpstack, rabbitmq, mqtt_admin
):
    class _StubDb:
        def get(self, model, pk):
            return SimpleNamespace(id=pk)

        def scalars(self, statement):
            text = str(statement)

            def one_or_none():
                if "tenant_quota" in text:
                    return None
                return SimpleNamespace(
                    id=tenant_id,
                    max_device_count=0,
                    max_gateway_count=0,
                    can_have_gateways=False,
                )

            return SimpleNamespace(
                first=lambda: None,
                one_or_none=one_or_none,
            )

        def add(self, obj) -> None:
            if hasattr(obj, "id") and obj.id is None:
                obj.id = uuid4()

        def scalar(self, *args, **kwargs):
            return None

        def flush(self) -> None:
            return None

        def commit(self) -> None:
            raise SQLAlchemyError("boom")

        def rollback(self) -> None:
            return None

    tenant_id = uuid4()
    payload = ApplicationCreate(name="Fazenda", description="")

    with pytest.raises(HTTPException) as exc_info:
        create_application(
            tenant_id=tenant_id,
            payload=payload,
            response=Response(),
            db=_StubDb(),
            chirpstack=chirpstack,
            rabbitmq=rabbitmq,
            mqtt_admin=mqtt_admin,
            principal=None,
        )

    assert exc_info.value.status_code == 500
    assert chirpstack.deleted_applications == [
        chirpstack.applications[0]["id"]
    ]
    assert rabbitmq.deleted_users == [
        f"tenant.{chirpstack.applications[0]['id']}"
    ]


def test_create_application_provisions_rabbitmq_tenant(rabbitmq):
    tenant_id = _create_tenant()

    created = client.post(
        _applications_url(tenant_id), json={"name": "Fazenda"}
    ).json()

    app_id = created["id"]
    user = tenant_user(app_id)
    assert user in rabbitmq.users
    assert rabbitmq.users[user] == derive_tenant_password(
        app_id, settings.rabbitmq_tenant_secret
    )
    assert rabbitmq.permissions[user] == tenant_namespace_regex(app_id)


def test_create_application_provisions_mqtt_tenant(mqtt_admin):
    tenant_id = _create_tenant()

    created = client.post(
        _applications_url(tenant_id), json={"name": "Fazenda"}
    ).json()

    app_id = created["id"]
    assert mqtt_admin.provisioned == [
        (
            app_id,
            derive_mqtt_tenant_password(
                app_id, settings.mosquitto_tenant_secret
            ),
        )
    ]


def test_create_application_mqtt_failure_returns_502_and_compensates(
    chirpstack, rabbitmq, mqtt_admin
):
    tenant_id = _create_tenant()
    mqtt_admin.error = ExternalServiceError(
        "mosquitto", "provision_tenant", "boom"
    )

    response = client.post(
        _applications_url(tenant_id), json={"name": "Fazenda"}
    )

    assert response.status_code == 502
    assert response.json() == {
        "detail": "Failed to provision MQTT tenant: boom"
    }
    app_id = chirpstack.applications[0]["id"]
    assert chirpstack.deleted_applications == [app_id]
    assert rabbitmq.deleted_users == [f"tenant.{app_id}"]
    assert client.get(_applications_url(tenant_id)).json() == []


def test_create_application_rabbitmq_failure_returns_502_and_compensates(
    chirpstack, rabbitmq
):
    tenant_id = _create_tenant()
    rabbitmq.error = ExternalServiceError("rabbitmq", "put_user", "boom")

    response = client.post(
        _applications_url(tenant_id), json={"name": "Fazenda"}
    )

    assert response.status_code == 502
    assert response.json() == {
        "detail": "Failed to provision RabbitMQ tenant: boom"
    }
    assert len(chirpstack.applications) == 1
    assert chirpstack.deleted_applications == [
        chirpstack.applications[0]["id"]
    ]
    assert client.get(_applications_url(tenant_id)).json() == []


def test_delete_application_removes_rabbitmq_user(rabbitmq, db_session):
    tenant_id = _create_tenant()
    created = client.post(
        _applications_url(tenant_id), json={"name": "Fazenda"}
    ).json()

    response = _delete_application(db_session, tenant_id, created["id"])

    assert response.status_code == 204
    assert rabbitmq.deleted_users == [tenant_user(created["id"])]


def test_delete_application_removes_mqtt_tenant(mqtt_admin, db_session):
    tenant_id = _create_tenant()
    created = client.post(
        _applications_url(tenant_id), json={"name": "Fazenda"}
    ).json()

    response = _delete_application(db_session, tenant_id, created["id"])

    assert response.status_code == 204
    assert mqtt_admin.deleted == [created["id"]]


def test_delete_application_mqtt_failure_is_best_effort(
    mqtt_admin, db_session
):
    tenant_id = _create_tenant()
    created = client.post(
        _applications_url(tenant_id), json={"name": "Fazenda"}
    ).json()
    mqtt_admin.error = ExternalServiceError(
        "mosquitto", "delete_tenant", "boom"
    )

    response = _delete_application(db_session, tenant_id, created["id"])

    assert response.status_code == 204
    assert mqtt_admin.deleted == []
    assert (
        client.get(
            f"{_applications_url(tenant_id)}/{created['id']}"
        ).status_code
        == 404
    )


def test_create_application_without_mqtt_admin_succeeds(chirpstack):
    from control_api.dependencies import get_mqtt_admin_client

    tenant_id = _create_tenant()
    original = app.dependency_overrides[get_mqtt_admin_client]
    app.dependency_overrides[get_mqtt_admin_client] = lambda: None
    try:
        response = client.post(
            _applications_url(tenant_id), json={"name": "Fazenda"}
        )
    finally:
        app.dependency_overrides[get_mqtt_admin_client] = original

    assert response.status_code == 201
    assert len(chirpstack.applications) == 1


def test_delete_application_deprovisions_container_and_network(
    provisioner, db_session
):
    tenant_id = _create_tenant()
    created = client.post(
        _applications_url(tenant_id), json={"name": "Fazenda"}
    ).json()

    response = _delete_application(db_session, tenant_id, created["id"])

    assert response.status_code == 204
    assert provisioner.deprovisioned == [created["id"]]


def test_delete_application_deprovision_failure_returns_502(
    chirpstack, provisioner, db_session
):
    tenant_id = _create_tenant()
    created = client.post(
        _applications_url(tenant_id), json={"name": "Fazenda"}
    ).json()
    provisioner.error = ProvisionerClientError(
        "Provisioner error: docker unavailable",
        grpc_code=None,
    )

    response = _delete_application(db_session, tenant_id, created["id"])

    assert response.status_code == 502
    assert response.json() == {
        "detail": "Failed to deprovision application: "
        "Provisioner error: docker unavailable"
    }
    assert chirpstack.deleted_applications == []
    assert (
        client.get(
            f"{_applications_url(tenant_id)}/{created['id']}"
        ).status_code
        == 200
    )


def test_delete_application_deprovision_unimplemented_skips_cleanup(
    provisioner, db_session
):
    tenant_id = _create_tenant()
    created = client.post(
        _applications_url(tenant_id), json={"name": "Fazenda"}
    ).json()
    provisioner.error = ProvisionerClientError(
        "Provisioner error: Method not found",
        status_code=502,
        grpc_code=grpc.StatusCode.UNIMPLEMENTED,
    )

    response = _delete_application(db_session, tenant_id, created["id"])

    assert response.status_code == 204
    assert (
        client.get(
            f"{_applications_url(tenant_id)}/{created['id']}"
        ).status_code
        == 404
    )


def test_delete_application_deprovision_unavailable_returns_503(
    chirpstack, provisioner, db_session
):
    tenant_id = _create_tenant()
    created = client.post(
        _applications_url(tenant_id), json={"name": "Fazenda"}
    ).json()
    provisioner.error = ProvisionerClientError(
        "Provisioner error: unavailable",
        status_code=503,
        grpc_code=grpc.StatusCode.UNAVAILABLE,
    )

    response = _delete_application(db_session, tenant_id, created["id"])

    assert response.status_code == 503
    assert response.json() == {
        "detail": "Failed to deprovision application: "
        "Provisioner error: unavailable"
    }
    assert chirpstack.deleted_applications == []
    assert (
        client.get(
            f"{_applications_url(tenant_id)}/{created['id']}"
        ).status_code
        == 200
    )


def test_delete_application_with_active_provisioning_job_returns_409(
    provisioner,
):
    tenant_id = _create_tenant()
    created = client.post(
        _applications_url(tenant_id), json={"name": "Fazenda"}
    ).json()
    client.post(f"{_applications_url(tenant_id)}/{created['id']}/provision")

    response = client.delete(f"{_applications_url(tenant_id)}/{created['id']}")

    assert response.status_code == 409
    assert response.json() == {
        "detail": "Application provisioning is in progress; retry later."
    }
    assert provisioner.deprovisioned == []


def test_delete_application_without_provisioner_skips_docker_cleanup(
    db_session,
):
    app.dependency_overrides[get_docker_provisioner_client] = lambda: None
    tenant_id = _create_tenant()
    created = client.post(
        _applications_url(tenant_id), json={"name": "Fazenda"}
    ).json()

    response = _delete_application(db_session, tenant_id, created["id"])

    assert response.status_code == 204


def test_member_cannot_access_application_of_other_tenant(
    db_session, jwt_private_key
):
    tenant_a = _create_tenant("Tenant A")
    tenant_b = _create_tenant("Tenant B")
    application_b = client.post(
        _applications_url(tenant_b), json={"name": "App B"}
    ).json()
    headers = _jwt_headers(jwt_private_key, tenant_a)

    listing = client.get(_applications_url(tenant_b), headers=headers)
    detail = client.get(
        f"{_applications_url(tenant_b)}/{application_b['id']}",
        headers=headers,
    )
    create = client.post(
        _applications_url(tenant_b),
        headers=headers,
        json={"name": "Nova"},
    )
    status = client.get(
        f"{_applications_url(tenant_b)}/{application_b['id']}/status",
        headers=headers,
    )
    patch = client.patch(
        f"{_applications_url(tenant_b)}/{application_b['id']}",
        headers=headers,
        json={"name": "Hijack"},
    )
    delete = client.delete(
        f"{_applications_url(tenant_b)}/{application_b['id']}",
        headers=headers,
    )
    provision = client.post(
        f"{_applications_url(tenant_b)}/{application_b['id']}/provision",
        headers=headers,
    )

    for response in (
        listing,
        detail,
        create,
        status,
        patch,
        delete,
        provision,
    ):
        assert response.status_code == 403
        assert response.json() == {"detail": "Tenant access denied"}


def test_delete_application_tolerates_chirpstack_not_found(
    chirpstack, db_session
):
    tenant_id = _create_tenant()
    created = client.post(
        _applications_url(tenant_id), json={"name": "Fazenda"}
    ).json()

    class _NotFound(grpc.RpcError):
        def code(self):
            return grpc.StatusCode.NOT_FOUND

        def details(self) -> str:
            return "not found"

    chirpstack.application_error = ExternalServiceError(
        "chirpstack",
        "delete_application",
        "not found",
        original_error=_NotFound(),
    )

    response = _delete_application(db_session, tenant_id, created["id"])

    assert response.status_code == 204
