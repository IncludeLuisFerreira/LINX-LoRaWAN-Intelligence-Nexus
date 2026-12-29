import uuid
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    String,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from linx_shared.db.base_class import Base

if TYPE_CHECKING:
    from linx_shared.models.tenant import Tenant

# Recursos de quota por tenant (#444). ``limit=0`` explícito bloqueia o
# recurso com 403 ``feature_disabled``; ausência de linha cai no legado
# (devices/gateways) ou é ilimitado (demais recursos).
QUOTA_APPLICATIONS = "applications"
QUOTA_DEVICES = "devices"
QUOTA_GATEWAYS = "gateways"
QUOTA_CONTAINERS = "containers"
QUOTA_DOWNLINKS_PER_DAY = "downlinks_per_day"
QUOTA_UPLINKS_PER_DAY = "uplinks_per_day"
QUOTA_STORAGE_BYTES = "storage_bytes"
QUOTA_API_REQUESTS_PER_DAY = "api_requests_per_day"
QUOTA_WEBHOOK_DELIVERIES_PER_DAY = "webhook_deliveries_per_day"

QUOTA_RESOURCES = (
    QUOTA_APPLICATIONS,
    QUOTA_DEVICES,
    QUOTA_GATEWAYS,
    QUOTA_CONTAINERS,
    QUOTA_DOWNLINKS_PER_DAY,
    QUOTA_UPLINKS_PER_DAY,
    QUOTA_STORAGE_BYTES,
    QUOTA_API_REQUESTS_PER_DAY,
    QUOTA_WEBHOOK_DELIVERIES_PER_DAY,
)


class TenantQuota(Base):
    """Override de limite de um recurso para um tenant."""

    __tablename__ = "tenant_quota"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenant.id", ondelete="CASCADE"),
        primary_key=True,
    )

    resource: Mapped[str] = mapped_column(
        String(50),
        primary_key=True,
    )

    limit: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        default=0,
        server_default="0",
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    __table_args__ = (
        CheckConstraint(
            '"limit" >= 0', name="ck_tenant_quota_limit_non_negative"
        ),
    )

    tenant: Mapped["Tenant"] = relationship(back_populates="quotas")
