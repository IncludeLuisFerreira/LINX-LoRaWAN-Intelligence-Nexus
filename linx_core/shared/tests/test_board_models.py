"""Schema das tabelas de integração de boards IoT (#TBD)."""

from sqlalchemy.dialects.postgresql import UUID as PGUUID

from linx_shared.models import Base, BoardDelivery, BoardIntegration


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


def test_board_delivery_table_shape():
    assert BoardDelivery.__tablename__ == "board_deliveries"
    table = _table("board_deliveries")
    assert table is BoardDelivery.__table__
    assert isinstance(table.c.integration_id.type, PGUUID)
    assert "uq_board_deliveries_integration_event" in {
        c.name for c in table.constraints
    }
    assert "ck_board_deliveries_status" in {c.name for c in table.constraints}
    integration_fk = next(iter(table.c.integration_id.foreign_keys))
    assert integration_fk.target_fullname == "board_integrations.id"
