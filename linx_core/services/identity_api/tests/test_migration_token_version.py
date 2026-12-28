"""Testes da migration token_version (#446) em Postgres real."""

import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config

ALEMBIC_INI = Path(__file__).resolve().parents[3] / "alembic.ini"
PARENT_REVISION = "b445c1d2e3f4"
TARGET_REVISION = "f1a2b3c4d5e6"


@pytest.fixture
def migration_db(monkeypatch):
    from linx_shared.core.config import settings as shared_settings

    schema = f"migration_446_{uuid.uuid4().hex[:8]}"
    admin = sa.create_engine(shared_settings.database_url)
    with admin.begin() as connection:
        connection.execute(sa.text(f'CREATE SCHEMA "{schema}"'))

    separator = "&" if "?" in shared_settings.database_url else "?"
    schema_url = (
        f"{shared_settings.database_url}{separator}"
        f"options=-csearch_path={schema}"
    )
    monkeypatch.setattr(shared_settings, "database_url", schema_url)

    engine = sa.create_engine(schema_url)
    config = Config(str(ALEMBIC_INI))
    try:
        yield SimpleNamespace(config=config, engine=engine, schema=schema)
    finally:
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(sa.text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def _insert_user(migration_db) -> uuid.UUID:
    user_id = uuid.uuid4()
    with migration_db.engine.begin() as connection:
        connection.execute(
            sa.text(
                'INSERT INTO "user" (id, created_at, updated_at, email, '
                "password_hash, is_admin, is_active, email_verified, note) "
                "VALUES (:id, now(), now(), 'legacy@example.com', 'hash', "
                "false, true, false, '')"
            ),
            {"id": user_id},
        )
    return user_id


def test_token_version_added_not_null_default_zero_for_existing_rows(
    migration_db,
):
    command.upgrade(migration_db.config, PARENT_REVISION)
    user_id = _insert_user(migration_db)

    command.upgrade(migration_db.config, TARGET_REVISION)

    with migration_db.engine.connect() as connection:
        value = connection.execute(
            sa.text('SELECT token_version FROM "user" WHERE id = :id'),
            {"id": user_id},
        ).scalar_one()
        nullable = connection.execute(
            sa.text(
                "SELECT is_nullable FROM information_schema.columns "
                "WHERE table_schema = :schema AND table_name = 'user' "
                "AND column_name = 'token_version'"
            ),
            {"schema": migration_db.schema},
        ).scalar_one()
    assert value == 0
    assert nullable == "NO"


def test_token_version_migration_downgrade_removes_column(migration_db):
    command.upgrade(migration_db.config, TARGET_REVISION)
    command.downgrade(migration_db.config, PARENT_REVISION)

    with migration_db.engine.connect() as connection:
        columns = set(
            connection.execute(
                sa.text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema = :schema AND table_name = 'user'"
                ),
                {"schema": migration_db.schema},
            ).scalars()
        )
    assert "token_version" not in columns
