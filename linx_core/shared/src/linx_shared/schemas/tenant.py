from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from linx_shared.core.uuid4 import UUID4
from linx_shared.plan_catalog import normalize_plan


class TenantBase(BaseModel):
    # A coluna `tenant.name` é String(100) e o signup Cognito gera nomes de
    # até 74 chars; requests precisam aceitar o mesmo limite da response.
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=100)


class TenantCreate(TenantBase):
    modality: Literal["saas", "infra"] = "saas"
    plan: Literal["free", "standard", "pro"] = "free"


class TenantUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, min_length=1, max_length=100)
    modality: Literal["saas", "infra"] | None = None
    plan: Literal["free", "standard", "pro"] | None = None
    # Plano opcional de retenção em tags["plan"] (whitelist fechada).
    # Demais tags são preservadas pelo caller.
    tags: dict[str, str] | None = None

    @field_validator("tags")
    @classmethod
    def _validate_plan_tag(cls, value: dict[str, str] | None):
        if value is not None and "plan" in value:
            if normalize_plan(value["plan"], fallback=None) is None:
                raise ValueError("tags.plan must be free, standard or pro")
        return value


class TenantProvision(BaseModel):
    """Payload interno do signup Cognito (``identity_api``)."""

    user_id: UUID4
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=100)
    modality: Literal["saas", "infra"] = "saas"
    plan: Literal["free", "standard", "pro"] = "free"


class TenantResponse(TenantBase):
    model_config = ConfigDict(from_attributes=True)

    id: UUID4
    created_at: datetime
    updated_at: datetime
    tags: dict[str, str] = Field(default_factory=dict)
    modality: Literal["saas", "infra"] = "saas"
    plan: Literal["free", "standard", "pro"] = "free"
