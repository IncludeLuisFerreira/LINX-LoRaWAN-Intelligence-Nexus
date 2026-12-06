from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from linx_shared.jobs.constants import (
    JOB_EXCHANGE,
    JOB_TYPE_PROVISION_APPLICATION,
    PROVISIONING_REQUESTED,
)
from linx_shared.models.job import Job
from linx_shared.models.tenant import Tenant
from sqlalchemy.orm import Session

from control_api.main import app

SERVICE_TOKEN = "test-service-token-0123456789abcdef"
client = TestClient(app, headers={"X-Service-Token": SERVICE_TOKEN})


def _seed_job(
    db_session: Session,
    *,
    status: str,
    result: dict | None = None,
    error: dict | None = None,
) -> Job:
    tenant = Tenant(name="Tenant Jobs")
    db_session.add(tenant)
    db_session.flush()

    application_id = uuid4()
    job = Job(
        type=JOB_TYPE_PROVISION_APPLICATION,
        tenant_id=tenant.id,
        subject_id=application_id,
        status=status,
        payload={"application_id": str(application_id)},
        command_exchange=JOB_EXCHANGE,
        command_routing_key=PROVISIONING_REQUESTED,
        deduplication_key=f"seed:{uuid4()}",
        result=result,
        error=error,
    )
    db_session.add(job)
    db_session.commit()
    db_session.refresh(job)
    return job


def _job_url(tenant_id: UUID | str, job_id: UUID | str) -> str:
    return f"/api/v1/tenant/{tenant_id}/jobs/{job_id}"


def test_get_job_returns_result(db_session):
    job = _seed_job(db_session, status="succeeded", result={"port": 8421})

    response = client.get(f"/api/v1/tenant/{job.tenant_id}/jobs/{job.id}")

    assert response.status_code == 200
    assert response.json()["status"] == "succeeded"
    assert response.json()["result"] == {"port": 8421}


def test_get_job_from_other_tenant_returns_404(db_session):
    job = _seed_job(db_session, status="pending")

    response = client.get(_job_url(uuid4(), job.id))

    assert response.status_code == 404
    assert response.json() == {"detail": "Job not found!"}


def test_get_unknown_job_returns_404(db_session):
    job = _seed_job(db_session, status="pending")

    response = client.get(_job_url(job.tenant_id, uuid4()))

    assert response.status_code == 404


def test_failed_job_returns_error(db_session):
    error = {
        "code": "provisioner_unavailable",
        "message": "Provisioner error: unavailable",
        "retryable": True,
        "grpc_code": "UNAVAILABLE",
    }
    job = _seed_job(db_session, status="failed", error=error)

    response = client.get(_job_url(job.tenant_id, job.id))

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "failed"
    assert body["error"] == error
