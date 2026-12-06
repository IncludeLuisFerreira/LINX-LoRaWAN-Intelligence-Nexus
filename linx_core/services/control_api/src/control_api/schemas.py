import math
from datetime import datetime
from typing import Literal

from linx_shared.core.uuid4 import UUID4
from linx_shared.jobs.constants import JobStatus
from pydantic import BaseModel, ConfigDict, Field, field_validator


class JobAcceptedResponse(BaseModel):
    job_id: UUID4
    application_id: UUID4
    status: JobStatus
    created_at: datetime


class RuleCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tenant_id: UUID4 | None = None
    application_id: UUID4
    sensor_field: str = Field(min_length=1, max_length=100)
    operator: Literal[">", "<", "==", "!="]
    threshold: float
    action_type: Literal["downlink", "telegram", "email"]

    @field_validator("sensor_field")
    @classmethod
    def _strip_sensor_field(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("sensor_field must not be blank")
        return cleaned

    @field_validator("threshold")
    @classmethod
    def _finite_threshold(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("threshold must be finite")
        return value


class RuleResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID4
    tenant_id: UUID4
    application_id: UUID4
    sensor_field: str
    operator: str
    threshold: float
    action_type: str
    sync_status: str
    sync_attempts: int
    synced_at: datetime | None
    created_at: datetime
    updated_at: datetime


class JobErrorResponse(BaseModel):
    code: str
    message: str
    retryable: bool
    grpc_code: str | None = None


class JobStatusResponse(BaseModel):
    job_id: UUID4
    type: str
    tenant_id: UUID4
    subject_id: UUID4
    status: JobStatus
    attempts: int
    max_attempts: int
    result: dict | None
    error: JobErrorResponse | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
