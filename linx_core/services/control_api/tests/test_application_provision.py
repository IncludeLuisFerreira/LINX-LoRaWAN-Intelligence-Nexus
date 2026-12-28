from collections.abc import Generator
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from linx_shared.models.application import Application
from linx_shared.models.application_instance import ApplicationInstance
from linx_shared.models.job import Job
from linx_shared.models.job_outbox import JobOutbox
from linx_shared.security.secrets import derive_app_service_token
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from control_api.dependencies import get_chirpstack_client
from control_api.main import app
from tests.fakes import FakeChirpStackClient

SERVICE_TOKEN = "test-service-token-0123456789abcdef"
client = TestClient(app, headers={"X-Service-Token": SERVICE_TOKEN})


@pytest.fixture(autouse=True)
def _isolated_db(db_session: Session) -> Generator[None, None, None]:
    """Garante a transação isolada compartilhada com os testes."""
    yield


@pytest.fixture(autouse=True)
def chirpstack() -> Generator[FakeChirpStackClient, None, None]:
    fake = FakeChirpStackClient()

    def override_chirpstack() -> FakeChirpStackClient:
        return fake

    app.dependency_overrides[get_chirpstack_client] = override_chirpstack
    yield fake
    app.dependency_overrides.pop(get_chirpstack_client, None)


_test_db = None


@pytest.fixture(autouse=True)
def _db_context(db_session):
    global _test_db
    _test_db = db_session
    yield
    _test_db = None


def _create_tenant(name: str = "Tenant Provision") -> str:
    from linx_shared.models.tenant import Tenant

    assert _test_db is not None
    tenant = Tenant(name=name, description="")
    _test_db.add(tenant)
    _test_db.commit()
    _test_db.refresh(tenant)
    return str(tenant.id)


def _create_application(tenant_id: str, name: str = "App Provision") -> str:
    response = client.post(
        f"/api/v1/tenant/{tenant_id}/applications",
        json={"name": name},
    )
    assert response.status_code == 201
    return response.json()["id"]


def _provision_url(tenant_id: str, app_id: str) -> str:
    return f"/api/v1/tenant/{tenant_id}/applications/{app_id}/provision"


def test_create_application_enqueues_provisioning_job(db_session):
    tenant_id = _create_tenant()
    app_id = _create_application(tenant_id)

    job = db_session.query(Job).filter(Job.subject_id == UUID(app_id)).one()
    assert job.type == "provisioning.application"
    assert job.status == "pending"
    assert job.payload == {"application_id": app_id}

    outbox = db_session.query(JobOutbox).one()
    assert outbox.job_id == job.id
    assert outbox.exchange == "linx.jobs"
    assert outbox.routing_key == "provisioning.application.requested"


def test_create_application_creates_pending_instance(db_session):
    tenant_id = _create_tenant()
    app_id = _create_application(tenant_id)

    instance = (
        db_session.query(ApplicationInstance)
        .filter(ApplicationInstance.app_id == UUID(app_id))
        .one()
    )
    assert instance.status == "pending"
    assert instance.container_id is None
    assert instance.port is None
    assert instance.provisioned_at is None
    assert instance.telemetry_edge_url == (
        f"http://telemetry-edge-{app_id}:8000"
    )


def test_created_application_resolves_provisioned_edge_url(db_session):
    """Fluxo real: criação grava a URL determinística sem seed manual."""
    tenant_id = _create_tenant()
    app_id = _create_application(tenant_id)

    from control_api.config import settings

    response = client.get(
        f"/internal/v1/applications/{app_id}/telemetry-edge-url",
        headers={
            "X-Edge-Service-Token": derive_app_service_token(
                str(app_id), settings.app_service_token_pepper
            ),
            "X-Linx-App-Id": app_id,
        },
    )

    assert response.status_code == 200, response.text
    assert response.json() == {
        "telemetry_edge_url": f"http://telemetry-edge-{app_id}:8000"
    }


def test_auto_provisioning_job_is_reused_by_provision_endpoint(db_session):
    tenant_id = _create_tenant()
    app_id = _create_application(tenant_id)

    auto_job = (
        db_session.query(Job).filter(Job.subject_id == UUID(app_id)).one()
    )

    response = client.post(_provision_url(tenant_id, app_id))

    assert response.status_code == 202
    assert response.json()["job_id"] == str(auto_job.id)
    assert (
        db_session.query(Job).filter(Job.subject_id == UUID(app_id)).count()
        == 1
    )


def test_create_application_rolls_back_all_rows_when_enqueue_fails(
    db_session, monkeypatch
):
    from control_api.routes import application as application_routes

    original = application_routes.create_provisioning_job

    def fail_after_enqueue(
        db, tenant_id, application_id, max_attempts, *, commit
    ):
        original(
            db,
            tenant_id,
            application_id,
            max_attempts,
            commit=False,
        )
        raise SQLAlchemyError("boom")

    monkeypatch.setattr(
        application_routes,
        "create_provisioning_job",
        fail_after_enqueue,
    )
    tenant_id = _create_tenant()
    before_apps = db_session.query(Application).count()
    before_instances = db_session.query(ApplicationInstance).count()
    before_jobs = db_session.query(Job).count()
    before_outbox = db_session.query(JobOutbox).count()

    response = client.post(
        f"/api/v1/tenant/{tenant_id}/applications",
        json={"name": "Fazenda"},
    )

    assert response.status_code == 500
    assert response.json() == {"detail": "Failed to persist application!"}
    assert db_session.query(Application).count() == before_apps
    assert db_session.query(ApplicationInstance).count() == before_instances
    assert db_session.query(Job).count() == before_jobs
    assert db_session.query(JobOutbox).count() == before_outbox


def test_provision_returns_202_with_pending_job():
    tenant_id = _create_tenant()
    app_id = _create_application(tenant_id)

    response = client.post(_provision_url(tenant_id, app_id))

    assert response.status_code == 202
    body = response.json()
    assert body["status"] == "pending"
    assert body["application_id"] == app_id
    assert response.headers["Location"].endswith(
        f"/api/v1/tenant/{tenant_id}/jobs/{body['job_id']}"
    )


def test_duplicate_provision_returns_same_job():
    tenant_id = _create_tenant()
    app_id = _create_application(tenant_id)

    first = client.post(_provision_url(tenant_id, app_id))
    second = client.post(_provision_url(tenant_id, app_id))

    assert first.status_code == 202
    assert second.status_code == 202
    assert first.json()["job_id"] == second.json()["job_id"]


def test_provision_creates_one_outbox_row(db_session):
    tenant_id = _create_tenant()
    app_id = _create_application(tenant_id)

    client.post(_provision_url(tenant_id, app_id))

    rows = db_session.query(JobOutbox).all()
    assert len(rows) == 1
    assert rows[0].exchange == "linx.jobs"
    assert rows[0].routing_key == "provisioning.application.requested"
    assert rows[0].payload["type"] == "provisioning.application"


def test_provision_outbox_has_no_secrets(db_session):
    tenant_id = _create_tenant()
    app_id = _create_application(tenant_id)

    client.post(_provision_url(tenant_id, app_id))

    payload = db_session.query(JobOutbox).one().payload
    serialized = str(payload).lower()
    assert "service_token" not in serialized
    assert "db_password" not in serialized
    assert "password" not in serialized


def test_provision_unknown_tenant_returns_404():
    response = client.post(_provision_url(str(uuid4()), str(uuid4())))

    assert response.status_code == 404
    assert response.json() == {"detail": "Tenant not found!"}


def test_provision_unknown_application_returns_404():
    tenant_id = _create_tenant()

    response = client.post(_provision_url(tenant_id, str(uuid4())))

    assert response.status_code == 404
    assert response.json() == {"detail": "Application not found!"}


def test_provision_application_from_other_tenant_returns_404():
    tenant_one = _create_tenant("Tenant Um")
    tenant_two = _create_tenant("Tenant Dois")
    app_id = _create_application(tenant_one)

    response = client.post(_provision_url(tenant_two, app_id))

    assert response.status_code == 404
    assert response.json() == {"detail": "Application not found!"}


def test_provision_requires_service_token():
    anonymous = TestClient(app)
    tenant_id = _create_tenant()
    app_id = _create_application(tenant_id)

    response = anonymous.post(_provision_url(tenant_id, app_id))

    assert response.status_code == 401


def test_provision_uses_configured_max_attempts(db_session, monkeypatch):
    from control_api.config import settings

    monkeypatch.setattr(settings, "job_max_attempts", 7)
    tenant_id = _create_tenant()
    app_id = _create_application(tenant_id)

    auto_job = (
        db_session.query(Job).filter(Job.subject_id == UUID(app_id)).one()
    )
    auto_job.status = "succeeded"
    db_session.commit()

    response = client.post(_provision_url(tenant_id, app_id))

    assert response.status_code == 202
    job = db_session.get(Job, UUID(response.json()["job_id"]))
    assert job is not None
    assert job.id != auto_job.id
    assert job.max_attempts == 7


def test_completed_job_allows_new_job(db_session):
    tenant_id = _create_tenant()
    app_id = _create_application(tenant_id)

    first = client.post(_provision_url(tenant_id, app_id))
    first_job = db_session.get(Job, UUID(first.json()["job_id"]))
    assert first_job is not None
    first_job.status = "succeeded"
    db_session.commit()

    second = client.post(_provision_url(tenant_id, app_id))

    assert second.status_code == 202
    assert second.json()["job_id"] != first.json()["job_id"]
    jobs = (
        db_session.query(Job)
        .filter(Job.tenant_id == UUID(tenant_id))
        .order_by(Job.created_at)
        .all()
    )
    assert len(jobs) == 2
