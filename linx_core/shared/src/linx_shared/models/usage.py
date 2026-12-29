"""Modelos de metering/billing agregado por tenant/app (#457).

``UsageDaily`` é o rollup diário por tenant/app/métrica/dia UTC. Métricas de
contador são incrementadas com ``value = value + delta``; ``storage_bytes`` é
um gauge diário (00:00 UTC) atualizado com valor absoluto (``SET``).
``UsageEvent`` garante idempotência dos deltas por ``(event_id, metric)``:
o delta só é aplicado depois de um claim único nessa tabela.

As tabelas não têm FK para tenant/app para preservar o histórico de uso após
teardown e permitir escrita best-effort em sessão própria sem reter a
transação crítica da operação medida.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timezone

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    Index,
    String,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from linx_shared.db.base_class import Base

USAGE_DEVICES = "devices"
USAGE_UPLINKS = "uplinks"
USAGE_DOWNLINKS = "downlinks"
USAGE_BYTES_UPLINK = "bytes_uplink"
USAGE_BYTES_DOWNLINK = "bytes_downlink"
USAGE_STORAGE_BYTES = "storage_bytes"
USAGE_API_REQUESTS = "api_requests"
USAGE_WEBHOOK_DELIVERIES = "webhook_deliveries"

USAGE_METRICS: tuple[str, ...] = (
    USAGE_DEVICES,
    USAGE_UPLINKS,
    USAGE_DOWNLINKS,
    USAGE_BYTES_UPLINK,
    USAGE_BYTES_DOWNLINK,
    USAGE_STORAGE_BYTES,
    USAGE_API_REQUESTS,
    USAGE_WEBHOOK_DELIVERIES,
)

USAGE_GAUGE_METRICS: frozenset[str] = frozenset({USAGE_STORAGE_BYTES})

_USAGE_METRICS_SQL = ", ".join(f"'{metric}'" for metric in USAGE_METRICS)


class UsageDaily(Base):
    """Contador/gauge diário de uso por tenant/app/métrica/dia UTC."""

    __tablename__ = "usage_daily"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
    )
    app_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
    )
    metric: Mapped[str] = mapped_column(
        String(32),
        primary_key=True,
    )
    day: Mapped[date] = mapped_column(
        Date,
        primary_key=True,
    )
    value: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        default=0,
        server_default="0",
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    __table_args__ = (
        CheckConstraint(
            f"metric IN ({_USAGE_METRICS_SQL})",
            name="ck_usage_daily_metric",
        ),
        CheckConstraint(
            "value >= 0", name="ck_usage_daily_value_non_negative"
        ),
        Index(
            "ix_usage_daily_tenant_metric_day",
            "tenant_id",
            "metric",
            "day",
        ),
    )


class UsageEvent(Base):
    """Claim idempotente de um delta de uso (event_id estável + métrica)."""

    __tablename__ = "usage_event"

    event_id: Mapped[str] = mapped_column(
        String(200),
        primary_key=True,
    )
    metric: Mapped[str] = mapped_column(
        String(32),
        primary_key=True,
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        nullable=False,
    )
    app_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        server_default="now()",
    )

    __table_args__ = (
        Index(
            "ix_usage_event_tenant_created",
            "tenant_id",
            "created_at",
        ),
    )
