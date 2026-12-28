import uuid
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from sqlalchemy import (
    DateTime,
    ForeignKey,
    LargeBinary,
    String,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from linx_shared.db.base_class import Base

if TYPE_CHECKING:
    from linx_shared.models.telemetry_field import TelemetryField


class Device(Base):
    """Representa um dispositivo LoRaWAN vinculado a uma aplicação."""

    __tablename__ = "devices"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )

    dev_eui: Mapped[str] = mapped_column(
        String(16),
        index=True,
        nullable=False,
    )

    app_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("application.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )

    device_profile_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        nullable=False,
    )

    join_eui: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
    )

    # Blob AES-256-GCM (versão + nonce + ciphertext/tag), nunca o app_key
    # em texto claro. A descriptografia fica no identity_api (#85).
    app_key: Mapped[bytes] = mapped_column(
        LargeBinary(),
        nullable=False,
    )

    nickname: Mapped[str | None] = mapped_column(String(50), nullable=True)

    # Preset/template inicial aplicado no provisionamento (#409). Rótulo
    # informativo, NÃO classificação rígida do device: a fonte de verdade da
    # renderização do dashboard são as linhas de ``telemetry_field``.
    sensor_type: Mapped[str | None] = mapped_column(String(50), nullable=True)

    # Perfil semântico por campo (dashboard adaptativo, #409).
    telemetry_fields: Mapped[list["TelemetryField"]] = relationship(
        "TelemetryField",
        cascade="all, delete-orphan",
        order_by="TelemetryField.sort_order",
    )

    # Vínculo southbound (#376): a conexão pode ser removida sem apagar o
    # device; o par (conexão, id externo) é único.
    network_connection_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("network_connections.id", ondelete="SET NULL"),
        nullable=True,
    )

    external_provider_device_id: Mapped[str | None] = mapped_column(
        String(128),
        nullable=True,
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

    __table_args__ = (
        UniqueConstraint(
            "app_id",
            "dev_eui",
            name="uq_devices_app_id_dev_eui",
        ),
        UniqueConstraint(
            "network_connection_id",
            "external_provider_device_id",
            name="uq_devices_network_connection_external_id",
        ),
    )
