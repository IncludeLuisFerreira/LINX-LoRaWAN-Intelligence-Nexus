import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    LargeBinary,
    String,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from linx_shared.db.base_class import Base

PROVIDER_TYPES = ("chirpstack", "ttn", "everynet", "generic_ingest")


class NetworkConnection(Base):
    """Conexão southbound de uma aplicação com um provedor de rede (#376)."""

    __tablename__ = "network_connections"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenant.id", ondelete="CASCADE"),
        nullable=False,
    )

    app_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("application.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )

    name: Mapped[str] = mapped_column(String(100), nullable=False)

    provider_type: Mapped[str] = mapped_column(String(32), nullable=False)

    # JSON do ``config`` criptografado (AES-256-GCM, envelope texto v1).
    # NULL indica conexão sem configuração (ex.: ChirpStack interno).
    config_encrypted: Mapped[bytes | None] = mapped_column(
        LargeBinary(),
        nullable=True,
    )

    # HMAC-SHA256 + pepper do token de ingestão; irreversível.
    ingest_token_hash: Mapped[bytes] = mapped_column(
        LargeBinary(),
        nullable=False,
    )

    is_default: Mapped[bool] = mapped_column(
        Boolean(),
        default=False,
        nullable=False,
    )

    status: Mapped[str] = mapped_column(
        String(16),
        default="active",
        nullable=False,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    __table_args__ = (
        CheckConstraint(
            "provider_type IN "
            "('chirpstack','ttn','everynet','generic_ingest')",
            name="ck_network_connections_provider_type",
        ),
        UniqueConstraint(
            "app_id", "name", name="uq_network_connections_app_name"
        ),
        UniqueConstraint(
            "ingest_token_hash",
            name="uq_network_connections_ingest_token_hash",
        ),
    )
