"""Testes da renomeação idempotente da version table do Alembic (#336).

Bancos migrados antes do rename têm `alembic_version_controle_api`; depois do
cutover, `alembic_version_control_api`. O helper `ensure_version_table` faz a
renomeação one-way e falha explicitamente quando as duas tabelas existem.

Os testes cobrem os dois caminhos de chamada: `Engine` (scripts/tests) e
`Connection` (migrations/env.py, dentro do advisory lock).
"""

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Connection, Engine

from control_api.alembic_support import (
    LEGACY_VERSION_TABLE,
    VERSION_TABLE,
    ensure_version_table,
)


def _make_engine_with_table(
    table: str,
) -> Engine:
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(
            text(
                f"CREATE TABLE {table} "
                "(version_num VARCHAR(32) NOT NULL, PRIMARY KEY (version_num))"
            )
        )
    return engine


def test_legacy_only_is_renamed() -> None:
    engine = _make_engine_with_table(LEGACY_VERSION_TABLE)

    ensure_version_table(engine)

    names = set(inspect(engine).get_table_names())
    assert VERSION_TABLE in names
    assert LEGACY_VERSION_TABLE not in names


def test_new_only_is_left_alone() -> None:
    engine = _make_engine_with_table(VERSION_TABLE)

    ensure_version_table(engine)

    names = set(inspect(engine).get_table_names())
    assert VERSION_TABLE in names
    assert LEGACY_VERSION_TABLE not in names


def test_empty_database_is_left_alone() -> None:
    engine = create_engine("sqlite://")

    ensure_version_table(engine)

    names = set(inspect(engine).get_table_names())
    assert VERSION_TABLE not in names


def test_both_tables_fail_explicitly() -> None:
    engine = _make_engine_with_table(LEGACY_VERSION_TABLE)
    with engine.begin() as conn:
        conn.execute(
            text(
                f"CREATE TABLE {VERSION_TABLE} "
                "(version_num VARCHAR(32) NOT NULL, PRIMARY KEY (version_num))"
            )
        )

    with pytest.raises(RuntimeError):
        ensure_version_table(engine)


# --- Caminho Connection (migrations/env.py) --------------------------------


def test_connection_with_legacy_table_is_renamed() -> None:
    engine = _make_engine_with_table(LEGACY_VERSION_TABLE)

    with engine.connect() as connection:
        ensure_version_table(connection)

    names = set(inspect(engine).get_table_names())
    assert VERSION_TABLE in names
    assert LEGACY_VERSION_TABLE not in names


def test_connection_with_both_tables_fails_explicitly() -> None:
    engine = _make_engine_with_table(LEGACY_VERSION_TABLE)
    with engine.begin() as conn:
        conn.execute(
            text(
                f"CREATE TABLE {VERSION_TABLE} "
                "(version_num VARCHAR(32) NOT NULL, PRIMARY KEY (version_num))"
            )
        )

    with engine.connect() as connection:
        with pytest.raises(RuntimeError):
            ensure_version_table(connection)


def test_connection_typed_parameter_is_accepted() -> None:
    """Garante o contrato Connection aceito pelo env.py (sem segundo begin)."""
    engine = _make_engine_with_table(LEGACY_VERSION_TABLE)

    with engine.connect() as connection:
        assert isinstance(connection, Connection)
        ensure_version_table(connection)


def test_connection_commit_is_visible_to_next_connection() -> None:
    """O rename precisa estar commitado antes da 2ª conexão do env.py.

    SQLite não serve aqui: DDL é efetivamente auto-commit. Em PostgreSQL o
    rename sem commit fica invisível para a conexão que roda as migrations.
    """
    from linx_shared.db.base import engine

    if engine.dialect.name != "postgresql":
        pytest.skip("Teste de visibilidade transacional exige PostgreSQL.")

    from sqlalchemy import create_engine
    from sqlalchemy.pool import NullPool

    # NullPool evita devolver ao pool uma conexão com search_path alterado.
    test_engine = create_engine(engine.url, poolclass=NullPool)
    schema = "cutover_visibility_test"
    try:
        with test_engine.begin() as connection:
            connection.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
            connection.execute(text(f"CREATE SCHEMA {schema}"))

        with test_engine.connect() as connection:
            connection.execute(text(f"SET search_path TO {schema}"))
            connection.execute(
                text(
                    f"CREATE TABLE {LEGACY_VERSION_TABLE} "
                    "(version_num VARCHAR(32) NOT NULL, "
                    "PRIMARY KEY (version_num))"
                )
            )
            connection.commit()

        with test_engine.connect() as connection:
            connection.execute(text(f"SET search_path TO {schema}"))
            ensure_version_table(connection)

        with test_engine.connect() as connection:
            connection.execute(text(f"SET search_path TO {schema}"))
            names = set(inspect(connection).get_table_names())
            assert VERSION_TABLE in names
            assert LEGACY_VERSION_TABLE not in names
    finally:
        with test_engine.begin() as connection:
            connection.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
        test_engine.dispose()
