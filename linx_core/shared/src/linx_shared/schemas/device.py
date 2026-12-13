from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from linx_shared.core.uuid4 import UUID4

_HEX16 = r"^[0-9a-fA-F]{16}$"
_HEX32 = r"^[0-9a-fA-F]{32}$"


class DeviceCreate(BaseModel):
    dev_eui: str = Field(pattern=_HEX16)
    app_id: UUID4
    join_eui: str = Field(pattern=_HEX16)
    app_key: str = Field(pattern=_HEX32)
    device_profile_id: UUID4
    nickname: str | None = Field(default=None, max_length=50)
    sensor_type: str | None = Field(default=None, max_length=50)

    @field_validator("dev_eui", "join_eui", "app_key")
    @classmethod
    def _normalize_hex(cls, value: str) -> str:
        return value.lower()

    @field_validator("nickname", mode="before")
    @classmethod
    def _normalize_nickname(cls, value: object) -> object:
        if value is None:
            return None
        if isinstance(value, str):
            cleaned = value.strip()
            return cleaned or None
        return value


class TelemetryFieldResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    field_name: str
    label: str | None
    unit: str | None
    chart_type: str
    aggregation: str
    min_value: float | None
    max_value: float | None
    sort_order: int


class DeviceResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID4
    dev_eui: str
    app_id: UUID4
    join_eui: str
    device_profile_id: UUID4
    nickname: str | None
    sensor_type: str | None
    telemetry_fields: list[TelemetryFieldResponse]
    created_at: datetime
    updated_at: datetime


class DeviceUpdate(BaseModel):
    nickname: str | None = Field(default=None, max_length=50)

    @field_validator("nickname", mode="before")
    @classmethod
    def _normalize_nickname(cls, value: object) -> object:
        if value is None:
            return None
        if isinstance(value, str):
            cleaned = value.strip()
            return cleaned or None
        return value
