from uuid import uuid4

from linx_shared.models.application import Application
from linx_shared.models.tenant import Tenant

from controle_api.models import Rule


def test_rule_defaults(db_session):
    tenant = Tenant(id=uuid4(), name="ACME")
    application = Application(id=uuid4(), tenant_id=tenant.id, name="Fábrica")
    db_session.add_all([tenant, application])
    db_session.flush()

    rule = Rule(
        tenant_id=tenant.id,
        application_id=application.id,
        sensor_field="temperatura",
        operator=">",
        threshold=40.0,
        action_type="downlink",
    )
    db_session.add(rule)
    db_session.commit()
    db_session.refresh(rule)

    assert rule.sync_status == "pending"
    assert rule.sync_attempts == 0
    assert rule.next_sync_attempt_at is None
    assert rule.id is not None
