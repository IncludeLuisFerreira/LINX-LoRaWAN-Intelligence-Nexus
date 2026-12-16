import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    LargeBinary,
    String,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from linx_shared.db.base_class import Base


class BoardIntegration(Base):
    """Registro da integração de uma aplicação com um board IoT.

    Após a remoção do fluxo outbound, linhas antigas permanecem como shell
    desabilitado (``enabled=False``, ``config={}``, sem credenciais) até o
    novo fluxo de leitura gerar sua própria credencial.
    """

    __tablename__ = "board_integrations"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )

    application_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("application.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )

    # Sem CHECK de propósito: um novo board não deve exigir migration.
    # O schema da API e o registry de adapters validam o valor.
    kind: Mapped[str] = mapped_column(String(32), nullable=False)

    enabled: Mapped[bool] = mapped_column(
        Boolean,
        default=True,
        server_default="true",
        nullable=False,
    )

    # Configuração não-secreta (base_url, mode, device_map, events...).
    config: Mapped[dict] = mapped_column(
        JSONB,
        default=dict,
        server_default="{}",
        nullable=False,
    )

    # Segredos cifrados (tokens por device). Nunca expostos pela API.
    credentials_encrypted: Mapped[bytes | None] = mapped_column(
        LargeBinary,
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
            "application_id",
            "kind",
            name="uq_board_integrations_application_kind",
        ),
        Index(
            "ix_board_integrations_application_enabled",
            "application_id",
            "enabled",
        ),
    )
