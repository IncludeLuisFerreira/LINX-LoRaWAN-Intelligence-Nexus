"""add telemetry_edge_url to application_instances

Revision ID: c2d3e4f5a6b7
Revises: b1c2d3e4f5a6
Create Date: 2026-12-14 00:00:02.000000

Guarda a URL interna do ``telemetry_edge`` do tenant por aplicação. O
``control_api`` usa essa URL para encaminhar o CRUD de webhooks e o
``integration_edge`` para resolver o edge do tenant.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c2d3e4f5a6b7"
down_revision: Union[str, Sequence[str], None] = "b1c2d3e4f5a6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "application_instances",
        sa.Column(
            "telemetry_edge_url",
            sa.String(length=255),
            nullable=True,
        ),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("application_instances", "telemetry_edge_url")
