import base64
import math
import re
from datetime import datetime
from typing import Literal

from linx_shared.core.uuid4 import UUID4
from linx_shared.jobs.constants import JobStatus
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    field_validator,
    model_validator,
)

_HEX16 = r"^[0-9a-fA-F]{16}$"
_MAX_DOWNLINK_BYTES = 242
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class NotificationContactCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    channel: Literal["email", "telegram"]
    label: str | None = Field(default=None, max_length=100)
    value: str = Field(min_length=1, max_length=254)

    @model_validator(mode="after")
    def _normalize(self) -> "NotificationContactCreate":
        self.value = self.value.strip()
        if not self.value:
            raise ValueError("value must not be blank")
        if self.channel == "email" and not _EMAIL_RE.match(self.value):
            raise ValueError("value must be a valid email")
        if self.label is not None:
            self.label = self.label.strip() or None
        return self


class NotificationContactUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str | None = Field(default=None, max_length=100)
    value: str | None = Field(default=None, max_length=254)

    @model_validator(mode="after")
    def _normalize(self) -> "NotificationContactUpdate":
        if self.value is not None:
            self.value = self.value.strip()
            if not self.value:
                raise ValueError("value must not be blank")
        if self.label is not None:
            self.label = self.label.strip() or None
        return self


class NotificationContactResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID4
    channel: str
    label: str | None
    value: str


def _decode_downlink_payload(value: str) -> bytes:
    try:
        decoded = base64.b64decode(value, validate=True)
    except ValueError as exc:
        raise ValueError("payload must be valid base64") from exc
    if not decoded:
        raise ValueError("payload must not be empty")
    if len(decoded) > _MAX_DOWNLINK_BYTES:
        raise ValueError(
            f"payload must be at most {_MAX_DOWNLINK_BYTES} bytes"
        )
    return decoded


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
    notification_contact_ids: list[UUID4] = Field(default_factory=list)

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


class RuleUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sensor_field: str | None = Field(
        default=None, min_length=1, max_length=100
    )
    operator: Literal[">", "<", "==", "!="] | None = None
    threshold: float | None = None
    action_type: Literal["downlink", "telegram", "email"] | None = None
    notification_contact_ids: list[UUID4] | None = None

    @field_validator("sensor_field")
    @classmethod
    def _strip_sensor_field(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("sensor_field must not be blank")
        return cleaned

    @field_validator("threshold")
    @classmethod
    def _finite_threshold(cls, value: float | None) -> float | None:
        if value is None:
            return None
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
    notification_contacts: list[NotificationContactResponse] = Field(
        default_factory=list
    )


class DownlinkCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dev_eui: str = Field(pattern=_HEX16)
    payload: str = Field(min_length=1)
    f_port: int = Field(default=1, ge=1, le=223)
    confirmed: bool = False

    _payload_bytes: bytes = PrivateAttr()

    @field_validator("dev_eui")
    @classmethod
    def _normalize_dev_eui(cls, value: str) -> str:
        return value.lower()

    @model_validator(mode="after")
    def _cache_decoded_payload(self) -> "DownlinkCreate":
        self._payload_bytes = _decode_downlink_payload(self.payload)
        return self

    def decoded_payload(self) -> bytes:
        return self._payload_bytes


class DownlinkResponse(BaseModel):
    status: Literal["queued"]


class AlertResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID4
    rule_id: UUID4
    dev_eui: str
    triggered_at: datetime
    message: str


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
