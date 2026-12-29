import uuid
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    String,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from linx_shared.db.base_class import Base

if TYPE_CHECKING:
    from linx_shared.models.application import Application
    from linx_shared.models.tenant_quota import TenantQuota
    from linx_shared.models.tenant_user import TenantUser


class Tenant(Base):
    """Representa um tenant (organização) do ChirpStack v4."""

    __tablename__ = "tenant"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    name: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
    )

    description: Mapped[str] = mapped_column(
        String,
        default="",
        nullable=False,
    )

    can_have_gateways: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        nullable=False,
    )

    max_gateway_count: Mapped[int] = mapped_column(
        BigInteger,
        default=0,
        nullable=False,
    )

    max_device_count: Mapped[int] = mapped_column(
        BigInteger,
        default=0,
        nullable=False,
    )

    private_gateways_up: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        nullable=False,
    )

    private_gateways_down: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        nullable=False,
    )

    modality: Mapped[str] = mapped_column(
        String(16),
        default="saas",
        server_default="saas",
        nullable=False,
    )

    plan: Mapped[str] = mapped_column(
        String(16),
        default="free",
        server_default="free",
        nullable=False,
    )

    tags: Mapped[dict[str, str]] = mapped_column(
        JSONB,
        default=dict,
        nullable=False,
    )

    applications: Mapped[list["Application"]] = relationship(
        back_populates="tenant",
        cascade="all, delete-orphan",
    )

    tenant_users: Mapped[list["TenantUser"]] = relationship(
        back_populates="tenant",
        cascade="all, delete-orphan",
    )

    quotas: Mapped[list["TenantQuota"]] = relationship(
        back_populates="tenant",
        cascade="all, delete-orphan",
    )

    __table_args__ = (
        CheckConstraint(
            "modality IN ('saas', 'infra')",
            name="ck_tenant_modality",
        ),
        CheckConstraint(
            "plan IN ('free', 'standard', 'pro')",
            name="ck_tenant_plan",
        ),
    )
