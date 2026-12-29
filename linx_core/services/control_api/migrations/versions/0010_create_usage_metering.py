"""create usage_daily and usage_event tables (#457)

Revision ID: e1f2a3b4c5d6
Revises: d0e1f2a3b4c5
Create Date: 2026-12-28

``usage_daily`` agrega contadores/gauge por tenant/app/métrica/dia UTC.
``usage_event`` é o claim idempotente por ``(event_id, metric)`` que precede
cada delta. Sem FKs para preservar o histórico após teardown.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "e1f2a3b4c5d6"
down_revision: Union[str, Sequence[str], None] = "e458f0a1b2c3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

METRICS = (
    "devices",
    "uplinks",
    "downlinks",
    "bytes_uplink",
    "bytes_downlink",
    "storage_bytes",
    "api_requests",
    "webhook_deliveries",
)
_METRICS_SQL = ", ".join(f"'{metric}'" for metric in METRICS)


def upgrade() -> None:
    bind = op.get_bind()
    inspector = inspect(bind)
    if not inspector.has_table("usage_daily"):
        op.create_table(
            "usage_daily",
            sa.Column("tenant_id", sa.UUID(), nullable=False),
            sa.Column("app_id", sa.UUID(), nullable=False),
            sa.Column("metric", sa.String(length=32), nullable=False),
            sa.Column("day", sa.Date(), nullable=False),
            sa.Column(
                "value",
                sa.BigInteger(),
                nullable=False,
                server_default="0",
            ),
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.text("now()"),
            ),
            sa.CheckConstraint(
                f"metric IN ({_METRICS_SQL})",
                name="ck_usage_daily_metric",
            ),
            sa.CheckConstraint(
                "value >= 0",
                name="ck_usage_daily_value_non_negative",
            ),
            sa.PrimaryKeyConstraint("tenant_id", "app_id", "metric", "day"),
        )
        op.create_index(
            "ix_usage_daily_tenant_metric_day",
            "usage_daily",
            ["tenant_id", "metric", "day"],
        )
    if not inspect(bind).has_table("usage_event"):
        op.create_table(
            "usage_event",
            sa.Column("event_id", sa.String(length=200), nullable=False),
            sa.Column("metric", sa.String(length=32), nullable=False),
            sa.Column("tenant_id", sa.UUID(), nullable=False),
            sa.Column("app_id", sa.UUID(), nullable=True),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.text("now()"),
            ),
            sa.PrimaryKeyConstraint("event_id", "metric"),
        )
        op.create_index(
            "ix_usage_event_tenant_created",
            "usage_event",
            ["tenant_id", "created_at"],
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = inspect(bind)
    if inspector.has_table("usage_event"):
        op.drop_index(
            "ix_usage_event_tenant_created", table_name="usage_event"
        )
        op.drop_table("usage_event")
    if inspect(bind).has_table("usage_daily"):
        op.drop_index(
            "ix_usage_daily_tenant_metric_day", table_name="usage_daily"
        )
        op.drop_table("usage_daily")
