"""Testes da migration c7e8f9a0b1c2 (criptografia de ``devices.app_key``).

Cada teste roda a cadeia de migrations em um schema Postgres descartável,
isolado do schema usado pelo restante da suíte. Como o Postgres tem DDL
transacional, o rollback de um upgrade que falha é verificado de verdade.
"""

import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config

from identity_api.crypto import decrypt_app_key, load_app_key_encryption_key

ALEMBIC_INI = Path(__file__).resolve().parents[3] / "alembic.ini"
PARENT_REVISION = "b8c9d0e1f2a3"
TARGET_REVISION = "c7e8f9a0b1c2"

APP_KEY = "00112233445566778899aabbccddeeff"
KEY_HEX = "11" * 32


def _clear_encryption_key(monkeypatch) -> None:
    monkeypatch.delenv("APP_KEY_ENCRYPTION_KEY", raising=False)
    monkeypatch.delenv("ENCRYPTION_KEY", raising=False)


@pytest.fixture
def migration_db(monkeypatch):
    """Cria um schema vazio e aponta o Alembic para ele."""
    from linx_shared.core.config import settings as shared_settings

    schema = f"migration_85_{uuid.uuid4().hex[:8]}"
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


def _insert_plaintext_device(
    migration_db, app_key: str = APP_KEY
) -> uuid.UUID:
    device_id = uuid.uuid4()
    tenant_id = uuid.uuid4()
    application_id = uuid.uuid4()
    with migration_db.engine.begin() as connection:
        connection.execute(
            sa.text(
                "INSERT INTO tenant (id, created_at, updated_at, name, "
                "description, can_have_gateways, max_gateway_count, "
                "max_device_count, private_gateways_up, "
                "private_gateways_down, tags) VALUES "
                "(:id, now(), now(), 'tenant-migration-test', '', false, "
                "0, 0, false, false, '{}'::jsonb)"
            ),
            {"id": tenant_id},
        )
        connection.execute(
            sa.text(
                "INSERT INTO application (id, tenant_id, created_at, "
                "updated_at, name, description, tags) VALUES "
                "(:id, :tenant_id, now(), now(), 'app-migration-test', '', "
                "'{}'::jsonb)"
            ),
            {"id": application_id, "tenant_id": tenant_id},
        )
        connection.execute(
            sa.text(
                "INSERT INTO devices (id, dev_eui, app_id, join_eui, "
                "app_key, created_at, updated_at, device_profile_id) VALUES "
                "(:id, :dev_eui, :app_id, :join_eui, :app_key, now(), now(), "
                ":device_profile_id)"
            ),
            {
                "id": device_id,
                "dev_eui": "1122334455667788",
                "app_id": application_id,
                "join_eui": "0102030405060708",
                "app_key": app_key,
                "device_profile_id": uuid.uuid4(),
            },
        )
    return device_id


def _current_revision(migration_db) -> str:
    with migration_db.engine.connect() as connection:
        return connection.execute(
            sa.text("SELECT version_num FROM alembic_version")
        ).scalar_one()


def _column_type(migration_db, column_name: str) -> str:
    with migration_db.engine.connect() as connection:
        return connection.execute(
            sa.text(
                "SELECT data_type FROM information_schema.columns "
                "WHERE table_schema = :schema AND table_name = 'devices' "
                "AND column_name = :column"
            ),
            {"schema": migration_db.schema, "column": column_name},
        ).scalar_one()


def _stored_app_key(migration_db, device_id: uuid.UUID):
    with migration_db.engine.connect() as connection:
        return connection.execute(
            sa.text("SELECT app_key FROM devices WHERE id = :id"),
            {"id": device_id},
        ).scalar_one()


def test_upgrade_empty_database_succeeds_without_key(
    migration_db, monkeypatch
):
    _clear_encryption_key(monkeypatch)
    command.upgrade(migration_db.config, PARENT_REVISION)

    command.upgrade(migration_db.config, TARGET_REVISION)

    assert _current_revision(migration_db) == TARGET_REVISION
    assert _column_type(migration_db, "app_key") == "bytea"


def test_upgrade_with_plaintext_rows_without_key_fails_and_rolls_back(
    migration_db, monkeypatch
):
    command.upgrade(migration_db.config, PARENT_REVISION)
    device_id = _insert_plaintext_device(migration_db)
    _clear_encryption_key(monkeypatch)

    with pytest.raises(ValueError, match="APP_KEY_ENCRYPTION_KEY"):
        command.upgrade(migration_db.config, TARGET_REVISION)

    assert _current_revision(migration_db) == PARENT_REVISION
    assert _column_type(migration_db, "app_key") == "character varying"
    assert _stored_app_key(migration_db, device_id) == APP_KEY
    with migration_db.engine.connect() as connection:
        has_temporary_column = connection.execute(
            sa.text(
                "SELECT count(*) FROM information_schema.columns "
                "WHERE table_schema = :schema AND table_name = 'devices' "
                "AND column_name = 'app_key_encrypted'"
            ),
            {"schema": migration_db.schema},
        ).scalar_one()
    assert has_temporary_column == 0


def test_upgrade_error_message_includes_device_id(migration_db, monkeypatch):
    command.upgrade(migration_db.config, PARENT_REVISION)
    device_id = _insert_plaintext_device(migration_db, app_key="not-hex")
    monkeypatch.setenv("APP_KEY_ENCRYPTION_KEY", KEY_HEX)

    with pytest.raises(RuntimeError, match=str(device_id)):
        command.upgrade(migration_db.config, TARGET_REVISION)

    assert _current_revision(migration_db) == PARENT_REVISION


def test_upgrade_backfills_existing_rows_with_encrypted_blob(
    migration_db, monkeypatch
):
    command.upgrade(migration_db.config, PARENT_REVISION)
    device_id = _insert_plaintext_device(migration_db)
    monkeypatch.setenv("APP_KEY_ENCRYPTION_KEY", KEY_HEX)

    command.upgrade(migration_db.config, TARGET_REVISION)

    assert _current_revision(migration_db) == TARGET_REVISION
    assert _column_type(migration_db, "app_key") == "bytea"
    blob = bytes(_stored_app_key(migration_db, device_id))
    assert blob != bytes.fromhex(APP_KEY)
    assert (
        decrypt_app_key(blob, load_app_key_encryption_key(KEY_HEX)) == APP_KEY
    )


def test_downgrade_error_message_includes_device_id(migration_db, monkeypatch):
    command.upgrade(migration_db.config, PARENT_REVISION)
    device_id = _insert_plaintext_device(migration_db)
    monkeypatch.setenv("APP_KEY_ENCRYPTION_KEY", KEY_HEX)
    command.upgrade(migration_db.config, TARGET_REVISION)
    with migration_db.engine.begin() as connection:
        connection.execute(
            sa.text("UPDATE devices SET app_key = :blob WHERE id = :id"),
            {"blob": b"\x02truncated", "id": device_id},
        )

    with pytest.raises(RuntimeError, match=str(device_id)):
        command.downgrade(migration_db.config, PARENT_REVISION)

    assert _current_revision(migration_db) == TARGET_REVISION


def test_downgrade_restores_hex_plaintext(migration_db, monkeypatch):
    command.upgrade(migration_db.config, PARENT_REVISION)
    device_id = _insert_plaintext_device(migration_db)
    monkeypatch.setenv("APP_KEY_ENCRYPTION_KEY", KEY_HEX)
    command.upgrade(migration_db.config, TARGET_REVISION)

    command.downgrade(migration_db.config, PARENT_REVISION)

    assert _current_revision(migration_db) == PARENT_REVISION
    assert _column_type(migration_db, "app_key") == "character varying"
    assert _stored_app_key(migration_db, device_id) == APP_KEY
