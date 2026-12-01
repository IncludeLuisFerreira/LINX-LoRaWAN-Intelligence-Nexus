"""encrypt devices app_key at rest

Revision ID: c7e8f9a0b1c2
Revises: b8c9d0e1f2a3
Create Date: 2026-12-01 18:00:00.000000

Substitui ``devices.app_key`` (hex em texto claro) por um blob binário
AES-256-GCM no formato ``versão + nonce + ciphertext/tag``. O backfill exige
``APP_KEY_ENCRYPTION_KEY`` quando já existem dispositivos; um banco vazio pode
ser migrado sem a chave.

O downgrade descriptografa os blobs e restaura o valor hex original.
"""

import os
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from linx_shared.core.config import require_secret

from identity_api.crypto import (
    APP_KEY_ENCRYPTION_KEY_ENV,
    LEGACY_ENCRYPTION_KEY_ENV,
    decrypt_app_key,
    encrypt_app_key,
    load_app_key_encryption_key,
)

# revision identifiers, used by Alembic.
revision: str = "c7e8f9a0b1c2"
down_revision: Union[str, Sequence[str], None] = "b8c9d0e1f2a3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _encryption_key() -> bytes:
    raw = (os.environ.get(APP_KEY_ENCRYPTION_KEY_ENV) or "").strip()
    if not raw:
        raw = os.environ.get(LEGACY_ENCRYPTION_KEY_ENV)
    raw = require_secret(APP_KEY_ENCRYPTION_KEY_ENV, raw)
    return load_app_key_encryption_key(raw)


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "devices",
        sa.Column("app_key_encrypted", sa.LargeBinary(), nullable=True),
    )

    bind = op.get_bind()
    rows = bind.execute(sa.text("SELECT id, app_key FROM devices")).all()
    if rows:
        key = _encryption_key()
        for row in rows:
            try:
                encrypted = encrypt_app_key(row.app_key, key)
                bind.execute(
                    sa.text(
                        "UPDATE devices SET app_key_encrypted = :blob "
                        "WHERE id = :device_id"
                    ),
                    {"blob": encrypted, "device_id": row.id},
                )
            except Exception as exc:
                raise RuntimeError(
                    f"failed to encrypt app_key (device {row.id}): {exc}"
                ) from exc

    op.drop_column("devices", "app_key")
    op.alter_column(
        "devices",
        "app_key_encrypted",
        new_column_name="app_key",
    )
    op.alter_column(
        "devices",
        "app_key",
        existing_type=sa.LargeBinary(),
        nullable=False,
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.add_column(
        "devices",
        sa.Column("app_key_plaintext", sa.String(length=32), nullable=True),
    )

    bind = op.get_bind()
    rows = bind.execute(sa.text("SELECT id, app_key FROM devices")).all()
    if rows:
        key = _encryption_key()
        for row in rows:
            try:
                plaintext = decrypt_app_key(row.app_key, key)
                bind.execute(
                    sa.text(
                        "UPDATE devices SET app_key_plaintext = :plaintext "
                        "WHERE id = :device_id"
                    ),
                    {"plaintext": plaintext, "device_id": row.id},
                )
            except Exception as exc:
                raise RuntimeError(
                    f"failed to decrypt app_key (device {row.id}): {exc}"
                ) from exc

    op.drop_column("devices", "app_key")
    op.alter_column(
        "devices",
        "app_key_plaintext",
        new_column_name="app_key",
    )
    op.alter_column(
        "devices",
        "app_key",
        existing_type=sa.String(length=32),
        nullable=False,
    )
