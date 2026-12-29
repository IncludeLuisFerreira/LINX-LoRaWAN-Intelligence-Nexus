"""add tenant modality and plan columns (#458)

Revision ID: e458a1b2c3d4
Revises: f1a2b3c4d5e6
Create Date: 2026-12-28

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "e458a1b2c3d4"
down_revision: Union[str, Sequence[str], None] = "f1a2b3c4d5e6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "tenant",
        sa.Column(
            "modality",
            sa.String(length=16),
            nullable=False,
            server_default="saas",
        ),
    )
    op.add_column(
        "tenant",
        sa.Column(
            "plan",
            sa.String(length=16),
            nullable=False,
            server_default="free",
        ),
    )
    op.create_check_constraint(
        "ck_tenant_modality",
        "tenant",
        "modality IN ('saas', 'infra')",
    )
    op.create_check_constraint(
        "ck_tenant_plan",
        "tenant",
        "plan IN ('free', 'standard', 'pro')",
    )
    op.execute("""
        UPDATE tenant
        SET plan = lower(tags->>'plan')
        WHERE lower(tags->>'plan') IN ('free', 'standard', 'pro')
        """)


def downgrade() -> None:
    op.drop_constraint("ck_tenant_plan", "tenant", type_="check")
    op.drop_constraint("ck_tenant_modality", "tenant", type_="check")
    op.drop_column("tenant", "plan")
    op.drop_column("tenant", "modality")
