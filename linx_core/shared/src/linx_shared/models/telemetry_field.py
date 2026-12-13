"""Perfil semântico de um campo de telemetria de um device (#409).

``telemetry_field`` guarda, por device, o que cada chave do ``payload``
significa para o dashboard (unidade, tipo de gráfico, agregação e escala do
gauge). A fonte de verdade da renderização são estas linhas — não
``Device.sensor_type``, que é só o preset inicial aplicado no provisionamento.
"""

import uuid

from sqlalchemy import (
    CheckConstraint,
    Float,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from linx_shared.db.base_class import Base


class TelemetryField(Base):
    __tablename__ = "telemetry_field"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )

    device_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("devices.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    field_name: Mapped[str] = mapped_column(String(100), nullable=False)

    label: Mapped[str | None] = mapped_column(String(100), nullable=True)

    unit: Mapped[str | None] = mapped_column(String(20), nullable=True)

    chart_type: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="line",
        server_default="line",
    )

    aggregation: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="none",
        server_default="none",
    )

    min_value: Mapped[float | None] = mapped_column(Float, nullable=True)

    max_value: Mapped[float | None] = mapped_column(Float, nullable=True)

    sort_order: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )

    __table_args__ = (
        UniqueConstraint(
            "device_id",
            "field_name",
            name="uq_telemetry_field_device_field",
        ),
        CheckConstraint(
            "chart_type IN ('line', 'gauge', 'number')",
            name="ck_telemetry_field_chart_type",
        ),
        CheckConstraint(
            "aggregation IN ('none', 'avg', 'sum')",
            name="ck_telemetry_field_aggregation",
        ),
    )
