from typing import Literal

from linx_shared.core.uuid4 import UUID4
from pydantic import BaseModel, ConfigDict, Field


class NotificationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    application_id: UUID4
    action_type: Literal["telegram", "email"] | None = None
    message: str = Field(min_length=1, max_length=4096)
    subject: str | None = Field(default=None, max_length=200)
    alert_id: UUID4 | None = None
    email_to: list[str] = Field(default_factory=list)
    telegram_chat_ids: list[str] = Field(default_factory=list)


class ChannelResultResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    channel: str
    ok: bool
    error: str | None = None


class NotificationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    application_id: str
    delivered: bool
    results: list[ChannelResultResponse]
