import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from linx_shared.db.base_class import Base


class BoardDelivery(Base):
    """Registro de tentativa de entrega a uma integração de board."""

    __tablename__ = "board_deliveries"

    id: Mapped[int] = mapped_column(
        BigInteger,
        primary_key=True,
        autoincrement=True,
    )

    integration_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("board_integrations.id", ondelete="CASCADE"),
        nullable=False,
    )

    application_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("application.id", ondelete="CASCADE"),
        nullable=False,
    )

    event_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        nullable=False,
    )

    event_type: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
    )

    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
    )

    attempts: Mapped[int] = mapped_column(
        SmallInteger,
        default=0,
        nullable=False,
    )

    last_status_code: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )

    last_error: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    next_attempt_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        index=True,
        nullable=False,
    )

    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    __table_args__ = (
        UniqueConstraint(
            "integration_id",
            "event_id",
            name="uq_board_deliveries_integration_event",
        ),
        CheckConstraint(
            "status IN " "('pending','success','failed','dead')",
            name="ck_board_deliveries_status",
        ),
        Index(
            "ix_board_deliveries_integration_created",
            "integration_id",
            "created_at",
        ),
        Index(
            "ix_board_deliveries_retry_pending",
            "status",
            "next_attempt_at",
        ),
    )
