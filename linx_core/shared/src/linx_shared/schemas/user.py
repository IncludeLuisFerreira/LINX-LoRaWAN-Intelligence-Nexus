from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from linx_shared.core.uuid4 import UUID4


class UserBase(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    note: str | None = Field(default=None, max_length=500)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        return value.strip().lower()


class UserCreate(UserBase):
    pass


class UserUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr | None = None
    password: str | None = Field(default=None, min_length=8, max_length=128)
    note: str | None = Field(default=None, max_length=500)
    is_active: bool | None = None
    role: Literal["admin", "member"] | None = None

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip().lower()


class UserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID4
    email: EmailStr
    is_admin: bool
    is_active: bool
    email_verified: bool
    note: str

    created_at: datetime
    updated_at: datetime


class InviteCreate(BaseModel):
    email: EmailStr
    role: Literal["admin", "member"]

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        return value.strip().lower()


class InviteResponse(BaseModel):
    invite_token: str
