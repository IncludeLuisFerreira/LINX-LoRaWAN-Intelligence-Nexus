"""add api credentials and request log tables

Revision ID: ffd4266acea2
Revises: c7e8f9a0b1c2
Create Date: 2026-12-12 00:00:00.000000

Cria ``api_credentials`` (chaves de API com HMAC+pepper) e
``api_request_log`` (auditoria de requisições). As colunas espelham os modelos
de ``linx_shared.models`` e ganham ``server_default`` para que escritores fora
do ORM também recebam os defaults definidos na spec §4.4.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "ffd4266acea2"
down_revision: Union[str, Sequence[str], None] = "c7e8f9a0b1c2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "api_credentials",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("application_id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("key_prefix", sa.String(length=24), nullable=False),
        sa.Column("key_hash", sa.LargeBinary(), nullable=False),
        sa.Column(
            "hash_version",
            sa.SmallInteger(),
            server_default=sa.text("1"),
            nullable=False,
        ),
        sa.Column(
            "scopes",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rotated_from_id", sa.UUID(), nullable=True),
        sa.Column("created_by", sa.UUID(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "jsonb_typeof(scopes) = 'array'",
            name="ck_api_credentials_scopes_type",
        ),
        sa.ForeignKeyConstraint(
            ["application_id"],
            ["application.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["rotated_from_id"],
            ["api_credentials.id"],
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["user.id"],
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_api_credentials_application_id",
        "api_credentials",
        ["application_id"],
        unique=False,
    )
    op.create_index(
        "ix_api_credentials_key_prefix",
        "api_credentials",
        ["key_prefix"],
        unique=True,
    )
    op.create_index(
        "ix_api_credentials_application_revoked_at",
        "api_credentials",
        ["application_id", "revoked_at"],
        unique=False,
    )

    op.create_table(
        "api_request_log",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("credential_id", sa.UUID(), nullable=True),
        sa.Column("application_id", sa.UUID(), nullable=True),
        sa.Column("method", sa.String(length=10), nullable=False),
        sa.Column("path", sa.Text(), nullable=False),
        sa.Column("status_code", sa.Integer(), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
        sa.Column("client_ip", postgresql.INET(), nullable=True),
        sa.Column("user_agent", sa.Text(), nullable=True),
        sa.Column("request_id", sa.UUID(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["credential_id"],
            ["api_credentials.id"],
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["application_id"],
            ["application.id"],
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_api_request_log_created_at",
        "api_request_log",
        ["created_at"],
        unique=False,
    )
    op.create_index(
        "ix_api_request_log_application_created_at",
        "api_request_log",
        ["application_id", sa.text("created_at DESC")],
        unique=False,
    )
    op.create_index(
        "ix_api_request_log_credential_created_at",
        "api_request_log",
        ["credential_id", sa.text("created_at DESC")],
        unique=False,
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(
        "ix_api_request_log_credential_created_at",
        table_name="api_request_log",
    )
    op.drop_index(
        "ix_api_request_log_application_created_at",
        table_name="api_request_log",
    )
    op.drop_index(
        "ix_api_request_log_created_at",
        table_name="api_request_log",
    )
    op.drop_table("api_request_log")
    op.drop_index(
        "ix_api_credentials_application_revoked_at",
        table_name="api_credentials",
    )
    op.drop_index(
        "ix_api_credentials_key_prefix",
        table_name="api_credentials",
    )
    op.drop_index(
        "ix_api_credentials_application_id",
        table_name="api_credentials",
    )
    op.drop_table("api_credentials")
