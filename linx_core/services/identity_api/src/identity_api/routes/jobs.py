from fastapi import APIRouter, Depends, HTTPException, status
from linx_shared.core.uuid4 import UUID4
from linx_shared.db.base import get_db
from linx_shared.jobs.constants import JobStatus
from linx_shared.models.user import User
from sqlalchemy.orm import Session

from identity_api.authorization import ensure_tenant_access
from identity_api.jobs import get_tenant_job
from identity_api.schemas import JobErrorResponse, JobStatusResponse
from identity_api.security import get_current_principal

router = APIRouter(prefix="/api/v1/tenant", tags=["Job"])


@router.get(
    "/{tenant_id}/jobs/{job_id}",
    status_code=status.HTTP_200_OK,
    response_model=JobStatusResponse,
    responses={status.HTTP_404_NOT_FOUND: {"description": "Job not found."}},
)
def get_job_status(
    tenant_id: UUID4,
    job_id: UUID4,
    db: Session = Depends(get_db),
    principal: User | None = Depends(get_current_principal),
):
    """Retorna o estado atual de um job do tenant informado."""
    ensure_tenant_access(db, principal, tenant_id)
    job = get_tenant_job(db, tenant_id, job_id)
    if job is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Job not found!",
        )
    return JobStatusResponse(
        job_id=job.id,
        type=job.type,
        tenant_id=job.tenant_id,
        subject_id=job.subject_id,
        status=JobStatus(job.status),
        attempts=job.attempts,
        max_attempts=job.max_attempts,
        result=job.result,
        error=(
            JobErrorResponse.model_validate(job.error)
            if job.error is not None
            else None
        ),
        created_at=job.created_at,
        started_at=job.started_at,
        finished_at=job.finished_at,
    )
