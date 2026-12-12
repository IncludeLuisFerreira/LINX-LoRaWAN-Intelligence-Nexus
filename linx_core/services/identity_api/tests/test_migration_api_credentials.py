"""Testes das migrations de credenciais de API e webhooks (issue #367).

Cada teste roda a cadeia completa de migrations em um schema Postgres
descartável, isolado do schema usado pelo restante da suíte. O upgrade é feito
até ``head`` para exercitar o encadeamento das duas migrations novas.
"""

import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlalchemy.exc import IntegrityError

ALEMBIC_INI = Path(__file__).resolve().parents[3] / "alembic.ini"
PARENT_REVISION = "c7e8f9a0b1c2"
NEW_TABLES = {
    "api_credentials",
    "api_request_log",
    "webhook_endpoints",
    "webhook_deliveries",
}


@pytest.fixture
def migration_db(monkeypatch):
    """Cria um schema vazio e aponta o Alembic para ele."""
    from linx_shared.core.config import settings as shared_settings

    schema = f"migration_a4_{uuid.uuid4().hex[:8]}"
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


def _table_names(migration_db) -> set[str]:
    with migration_db.engine.connect() as connection:
        return set(
            connection.execute(
                sa.text(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema = :schema"
                ),
                {"schema": migration_db.schema},
            ).scalars()
        )


def _index_names(migration_db) -> set[str]:
    with migration_db.engine.connect() as connection:
        return set(
            connection.execute(
                sa.text(
                    "SELECT indexname FROM pg_indexes "
                    "WHERE schemaname = :schema"
                ),
                {"schema": migration_db.schema},
            ).scalars()
        )


def _index_definition(migration_db, name: str) -> str:
    with migration_db.engine.connect() as connection:
        return connection.execute(
            sa.text(
                "SELECT indexdef FROM pg_indexes "
                "WHERE schemaname = :schema AND indexname = :name"
            ),
            {"schema": migration_db.schema, "name": name},
        ).scalar_one()


def _create_application(migration_db) -> uuid.UUID:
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
    return application_id


def _insert_credential(connection, application_id: uuid.UUID, key_prefix: str):
    return connection.execute(
        sa.text(
            "INSERT INTO api_credentials "
            "(id, application_id, name, key_prefix, key_hash) VALUES "
            "(:id, :application_id, 'credential-migration-test', "
            ":key_prefix, :key_hash)"
        ),
        {
            "id": uuid.uuid4(),
            "application_id": application_id,
            "key_prefix": key_prefix,
            "key_hash": b"hashed-secret",
        },
    )


def test_upgrade_creates_tables(migration_db):
    command.upgrade(migration_db.config, "head")

    assert NEW_TABLES <= _table_names(migration_db)

    indexes = _index_names(migration_db)
    assert {
        "ix_api_credentials_application_id",
        "ix_api_credentials_key_prefix",
        "ix_api_credentials_application_revoked_at",
        "ix_api_request_log_created_at",
        "ix_api_request_log_application_created_at",
        "ix_api_request_log_credential_created_at",
        "ix_webhook_endpoints_application_id",
        "ix_webhook_endpoints_application_enabled",
        "ix_webhook_deliveries_created_at",
        "ix_webhook_deliveries_webhook_created",
        "ix_webhook_deliveries_retry_pending",
        "ix_webhook_deliveries_application_created",
    } <= indexes

    assert "created_at DESC" in _index_definition(
        migration_db, "ix_api_request_log_application_created_at"
    )
    assert "WHERE" in _index_definition(
        migration_db, "ix_webhook_deliveries_retry_pending"
    )


def test_server_defaults_apply_to_raw_inserts(migration_db):
    command.upgrade(migration_db.config, "head")
    application_id = _create_application(migration_db)

    with migration_db.engine.begin() as connection:
        credential = connection.execute(
            sa.text(
                "INSERT INTO api_credentials "
                "(id, application_id, name, key_prefix, key_hash) VALUES "
                "(:id, :application_id, 'credential-migration-test', "
                "'linx_live_defaults', :key_hash) "
                "RETURNING hash_version, scopes, created_at"
            ),
            {
                "id": uuid.uuid4(),
                "application_id": application_id,
                "key_hash": b"hashed-secret",
            },
        ).one()
        assert credential.hash_version == 1
        assert credential.scopes == []
        assert credential.created_at is not None

        webhook = connection.execute(
            sa.text(
                "INSERT INTO webhook_endpoints "
                "(id, application_id, url, secret) VALUES "
                "(:id, :application_id, 'https://example.test/hook', "
                ":secret) RETURNING id, events, enabled, created_at, "
                "updated_at"
            ),
            {
                "id": uuid.uuid4(),
                "application_id": application_id,
                "secret": b"endpoint-secret",
            },
        ).one()
        assert webhook.events == ["up"]
        assert webhook.enabled is True
        assert webhook.created_at is not None
        assert webhook.updated_at is not None

        delivery = connection.execute(
            sa.text(
                "INSERT INTO webhook_deliveries "
                "(webhook_id, application_id, event_id, event_type, status) "
                "VALUES (:webhook_id, :application_id, :event_id, 'up', "
                "'pending') RETURNING attempts, created_at"
            ),
            {
                "webhook_id": webhook.id,
                "application_id": application_id,
                "event_id": uuid.uuid4(),
            },
        ).one()
        assert delivery.attempts == 0
        assert delivery.created_at is not None


def test_downgrade_drops_tables(migration_db):
    command.upgrade(migration_db.config, "head")
    assert NEW_TABLES <= _table_names(migration_db)

    command.downgrade(migration_db.config, PARENT_REVISION)

    assert _table_names(migration_db).isdisjoint(NEW_TABLES)


def test_key_prefix_unique_constraint(migration_db):
    command.upgrade(migration_db.config, "head")
    application_id = _create_application(migration_db)

    with migration_db.engine.begin() as connection:
        _insert_credential(connection, application_id, "linx_live_duplicated")

    with pytest.raises(IntegrityError):
        with migration_db.engine.begin() as connection:
            _insert_credential(
                connection, application_id, "linx_live_duplicated"
            )
