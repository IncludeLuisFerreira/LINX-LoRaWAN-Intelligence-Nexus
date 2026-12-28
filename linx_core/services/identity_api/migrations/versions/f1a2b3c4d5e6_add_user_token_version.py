"""add token_version to user

Revision ID: f1a2b3c4d5e6
Revises: a444b8c9d0e1
Create Date: 2026-12-27 00:00:00.000000

Versão global de credenciais do usuário (#446). Tokens emitidos antes da
coluna não têm a claim ``ver`` e são tratados como versão 0; um bump global
(desativação/remoção ou troca de papel global) os invalida.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f1a2b3c4d5e6"
down_revision: Union[str, Sequence[str], None] = "b445c1d2e3f4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "user",
        sa.Column(
            "token_version",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("user", "token_version")
