from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from linx_shared.core.uuid4 import UUID4


class TenantBase(BaseModel):
    # A coluna `tenant.name` é String(100) e o signup Cognito gera nomes de
    # até 74 chars; requests precisam aceitar o mesmo limite da response.
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=100)


class TenantCreate(TenantBase):
    pass


class TenantUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, min_length=1, max_length=100)
    # Plano opcional de retenção em tags["plan"] (whitelist validada na
    # resolução; não é auditoria). Demais tags são preservadas pelo caller.
    tags: dict[str, str] | None = None


class TenantProvision(BaseModel):
    """Payload interno do signup Cognito (``identity_api``)."""

    user_id: UUID4
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=100)


class TenantResponse(TenantBase):
    model_config = ConfigDict(from_attributes=True)

    id: UUID4
    created_at: datetime
    updated_at: datetime
    tags: dict[str, str] = Field(default_factory=dict)
