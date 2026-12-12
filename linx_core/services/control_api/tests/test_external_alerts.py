"""Rotas internas de alertas (#367)."""

import uuid

from control_api.models import Alert, Rule
from tests.external_helpers import client


def _rule(tenant_id, application_id) -> Rule:
    return Rule(
        id=uuid.uuid4(),
        tenant_id=tenant_id,
        application_id=application_id,
        sensor_field="temperature",
        operator=">",
        threshold=50.0,
        action_type="telegram",
    )


def _alert(rule_id, dev_eui: str, message: str) -> Alert:
    return Alert(
        id=uuid.uuid4(),
        rule_id=rule_id,
        dev_eui=dev_eui,
        message=message,
    )


def test_alerts_filtered_by_rule_app(external_context):
    credential = external_context.credential(["alerts:read"])
    other_app = external_context.create_app()

    own_rule = _rule(
        external_context.application.tenant_id,
        external_context.application.id,
    )
    other_rule = _rule(other_app.tenant_id, other_app.id)
    external_context.db.add_all([own_rule, other_rule])
    external_context.db.flush()
    external_context.db.add_all(
        [
            _alert(own_rule.id, "1122334455667788", "temperature > 50.0"),
            _alert(other_rule.id, "2233445566778899", "outra app"),
        ]
    )
    external_context.db.commit()

    response = client.get(
        f"/internal/v1/apps/{external_context.application.id}/alerts",
        headers=external_context.headers(credential),
    )

    assert response.status_code == 200, response.text
    alerts = response.json()
    assert len(alerts) == 1
    assert alerts[0]["dev_eui"] == "1122334455667788"
    assert alerts[0]["rule_id"] == str(own_rule.id)
