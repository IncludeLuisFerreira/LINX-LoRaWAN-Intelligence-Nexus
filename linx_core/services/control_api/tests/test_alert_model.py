"""Testes do model Alert (#336, schema mínimo da #93)."""

import uuid
from datetime import datetime, timezone
from uuid import uuid4

from linx_shared.models.application import Application
from linx_shared.models.tenant import Tenant

from control_api.models import Alert, Rule


def _make_rule(db_session) -> Rule:
    tenant = Tenant(id=uuid4(), name="ACME")
    application = Application(id=uuid4(), tenant_id=tenant.id, name="Fábrica")
    db_session.add_all([tenant, application])
    db_session.flush()

    rule = Rule(
        tenant_id=tenant.id,
        application_id=application.id,
        sensor_field="temperature",
        operator=">",
        threshold=50.0,
        action_type="telegram",
    )
    db_session.add(rule)
    db_session.commit()
    return rule


def test_alert_defaults(db_session):
    rule = _make_rule(db_session)

    alert = Alert(
        id=uuid.uuid4(),
        rule_id=rule.id,
        dev_eui="AABBCCDDEEFF0011",
        message="temperature > 50.0",
    )
    db_session.add(alert)
    db_session.commit()
    db_session.refresh(alert)

    assert alert.notified is False
    assert alert.triggered_at is not None
    assert alert.triggered_at.tzinfo is not None


def test_alert_generates_id_when_omitted(db_session):
    rule = _make_rule(db_session)

    alert = Alert(
        rule_id=rule.id,
        dev_eui="AABBCCDDEEFF0011",
        message="temperature > 50.0",
    )
    db_session.add(alert)
    db_session.commit()
    db_session.refresh(alert)

    assert alert.id is not None


def test_alert_triggered_at_is_utc_now(db_session):
    rule = _make_rule(db_session)

    before = datetime.now(timezone.utc)
    alert = Alert(
        id=uuid.uuid4(),
        rule_id=rule.id,
        dev_eui="AABBCCDDEEFF0011",
        message="temperature > 50.0",
    )
    db_session.add(alert)
    db_session.commit()

    assert alert.triggered_at >= before.replace(microsecond=0)


def test_alert_requires_dev_eui(db_session):
    rule = _make_rule(db_session)

    alert = Alert(id=uuid.uuid4(), rule_id=rule.id, dev_eui=None, message="x")
    db_session.add(alert)
    try:
        db_session.commit()
        raised = None
    except Exception as exc:  # noqa: BLE001
        raised = exc
        db_session.rollback()
    assert raised is not None


def test_alert_indexes_exist(db_session):
    from linx_shared.db.base import engine
    from sqlalchemy import inspect

    inspector = inspect(engine)
    indexes = inspector.get_indexes("alert")
    columns = {tuple(i["column_names"]) for i in indexes}

    assert ("rule_id",) in columns
    assert ("triggered_at",) in columns


def test_alert_cascades_on_rule_delete(db_session):
    rule = _make_rule(db_session)
    alert = Alert(
        id=uuid.uuid4(),
        rule_id=rule.id,
        dev_eui="AABBCCDDEEFF0011",
        message="temperature > 50.0",
    )
    db_session.add(alert)
    db_session.commit()

    db_session.delete(rule)
    db_session.commit()

    assert db_session.query(Alert).count() == 0
