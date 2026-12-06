from logging.config import fileConfig

import linx_shared.models  # noqa: F401
from alembic import context
from linx_shared.core.config import settings
from linx_shared.db.base_class import Base
from linx_shared.db.migration_lock import (
    acquire_migration_lock,
    release_migration_lock,
)
from sqlalchemy import engine_from_config, pool

import control_api.models  # noqa: F401
from control_api.alembic_support import ensure_version_table

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata
VERSION_TABLE = "alembic_version_control_api"

config.set_main_option("sqlalchemy.url", settings.database_url)


def run_migrations_offline() -> None:
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        version_table=VERSION_TABLE,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as lock_connection:
        acquire_migration_lock(lock_connection)
        try:
            ensure_version_table(lock_connection)
            with connectable.connect() as connection:
                context.configure(
                    connection=connection,
                    target_metadata=target_metadata,
                    version_table=VERSION_TABLE,
                )

                with context.begin_transaction():
                    context.run_migrations()
        finally:
            release_migration_lock(lock_connection)


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
