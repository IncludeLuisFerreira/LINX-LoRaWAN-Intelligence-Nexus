"""Schema das tabelas de integração de boards IoT (#TBD)."""

from sqlalchemy.dialects.postgresql import UUID as PGUUID

from linx_shared.models import Base, BoardIntegration


def _table(name):
    table = Base.metadata.tables.get(name)
    assert table is not None, f"{name} não registrada no metadata"
    return table


def test_board_integration_table_shape():
    assert BoardIntegration.__tablename__ == "board_integrations"
    table = _table("board_integrations")
    assert table is BoardIntegration.__table__
    assert {c.name for c in table.c} == {
        "id",
        "application_id",
        "kind",
        "enabled",
        "config",
        "credentials_encrypted",
        "created_at",
        "updated_at",
    }
    assert isinstance(table.c.application_id.type, PGUUID)
    assert "uq_board_integrations_application_kind" in {
        c.name for c in table.constraints
    }
    assert "ix_board_integrations_application_enabled" in {
        i.name for i in table.indexes
    }


def test_board_delivery_table_is_not_registered():
    assert "board_deliveries" not in Base.metadata.tables
