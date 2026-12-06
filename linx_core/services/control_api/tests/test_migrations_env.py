"""Testes da renomeação idempotente da version table do Alembic (#336).

Bancos migrados antes do rename têm `alembic_version_controle_api`; depois do
cutover, `alembic_version_control_api`. O helper `ensure_version_table` faz a
renomeação one-way e falha explicitamente quando as duas tabelas existem.
"""

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Engine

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
