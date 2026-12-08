from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from linx_shared.core.uuid4 import UUID4


class TenantBase(BaseModel):
    name: str = Field(min_length=1, max_length=50)
    description: str = Field(default="", max_length=100)


class TenantCreate(TenantBase):
    pass


class TenantUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=50)
    description: str | None = Field(default=None, min_length=1, max_length=100)


class TenantResponse(TenantBase):
    model_config = ConfigDict(from_attributes=True)

    name: str = Field(min_length=1, max_length=100)
    id: UUID4
    created_at: datetime
    updated_at: datetime
