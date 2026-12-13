"""add sensor_type and telemetry_field

Revision ID: e7a1b2c3d4f5
Revises: 0fa107dc14e4
Create Date: 2026-12-13 14:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e7a1b2c3d4f5"
down_revision: Union[str, Sequence[str], None] = "0fa107dc14e4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "devices",
        sa.Column("sensor_type", sa.String(length=50), nullable=True),
    )
    op.create_table(
        "telemetry_field",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "device_id",
            sa.UUID(),
            sa.ForeignKey("devices.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("field_name", sa.String(length=100), nullable=False),
        sa.Column("label", sa.String(length=100), nullable=True),
        sa.Column("unit", sa.String(length=20), nullable=True),
        sa.Column(
            "chart_type",
            sa.String(length=20),
            nullable=False,
            server_default="line",
        ),
        sa.Column(
            "aggregation",
            sa.String(length=20),
            nullable=False,
            server_default="none",
        ),
        sa.Column("min_value", sa.Float(), nullable=True),
        sa.Column("max_value", sa.Float(), nullable=True),
        sa.Column(
            "sort_order",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "device_id",
            "field_name",
            name="uq_telemetry_field_device_field",
        ),
        sa.CheckConstraint(
            "chart_type IN ('line', 'gauge', 'number')",
            name="ck_telemetry_field_chart_type",
        ),
        sa.CheckConstraint(
            "aggregation IN ('none', 'avg', 'sum')",
            name="ck_telemetry_field_aggregation",
        ),
    )
    op.create_index(
        "ix_telemetry_field_device_id",
        "telemetry_field",
        ["device_id"],
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("ix_telemetry_field_device_id", table_name="telemetry_field")
    op.drop_table("telemetry_field")
    op.drop_column("devices", "sensor_type")
