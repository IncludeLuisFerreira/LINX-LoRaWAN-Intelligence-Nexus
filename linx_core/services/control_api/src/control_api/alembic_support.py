"""Cutover one-way da version table do Alembic (#336).

Bancos criados antes do rename de `controle_api` para `control_api` usam a
tabela legada `alembic_version_controle_api`. `ensure_version_table` renomeia
a tabela legada para a nova antes de qualquer migration rodar:

- só a legada existe → `ALTER TABLE ... RENAME TO ...`;
- só a nova existe → nada a fazer;
- as duas existem → erro explícito (estado ambíguo, sem suporte dual-table).
"""

from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection, Engine

VERSION_TABLE = "alembic_version_control_api"
LEGACY_VERSION_TABLE = "alembic_version_controle_api"


def _rename(connection: Connection) -> None:
    connection.execute(
        text(
            f"ALTER TABLE {LEGACY_VERSION_TABLE} " f"RENAME TO {VERSION_TABLE}"
        )
    )


def ensure_version_table(engine: Engine | Connection) -> None:
    """Renomeia a version table legada para a nova, de forma idempotente.

    Aceita `Engine` (gerencia o próprio begin/commit) ou `Connection` —
    caminho de `migrations/env.py`, que executa dentro do advisory lock e
    **não** tolera um `begin()` aninhado. No caminho `Connection`, o commit do
    rename é feito aqui: o Alembic abre uma segunda conexão para rodar as
    migrations e, no PostgreSQL, DDL não commitado fica invisível para ela.
    """
    names = set(inspect(engine).get_table_names())
    has_legacy = LEGACY_VERSION_TABLE in names
    has_current = VERSION_TABLE in names

    if has_legacy and has_current:
        raise RuntimeError(
            f"Estado ambíguo: as tabelas '{LEGACY_VERSION_TABLE}' e "
            f"'{VERSION_TABLE}' existem. Renomeie manualmente antes de "
            "migrar — não há suporte dual-table."
        )

    if has_legacy:
        if isinstance(engine, Connection):
            _rename(engine)
            engine.commit()
        else:
            with engine.begin() as connection:
                _rename(connection)
