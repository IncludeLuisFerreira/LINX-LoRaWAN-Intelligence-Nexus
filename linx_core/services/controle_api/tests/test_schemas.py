import math
from uuid import uuid4

import pytest
from pydantic import ValidationError

from controle_api.schemas import RuleCreate


def test_rule_create_accepts_valid_payload():
    payload = RuleCreate(
        application_id=uuid4(),
        sensor_field=" temperatura ",
        operator=">",
        threshold=40.0,
        action_type="downlink",
    )
    assert payload.sensor_field == "temperatura"
    assert payload.tenant_id is None


@pytest.mark.parametrize("operator", [">", "<", "==", "!="])
def test_rule_create_accepts_all_operators(operator):
    assert (
        RuleCreate(
            application_id=uuid4(),
            sensor_field="temp",
            operator=operator,
            threshold=1,
            action_type="telegram",
        ).operator
        == operator
    )


@pytest.mark.parametrize("action", ["downlink", "telegram", "email"])
def test_rule_create_accepts_all_actions(action):
    assert (
        RuleCreate(
            application_id=uuid4(),
            sensor_field="temp",
            operator=">",
            threshold=1,
            action_type=action,
        ).action_type
        == action
    )


def test_rule_create_rejects_invalid_operator():
    with pytest.raises(ValidationError):
        RuleCreate(
            application_id=uuid4(),
            sensor_field="temp",
            operator=">=",
            threshold=1,
            action_type="downlink",
        )


def test_rule_create_rejects_blank_sensor_field():
    with pytest.raises(ValidationError):
        RuleCreate(
            application_id=uuid4(),
            sensor_field="   ",
            operator=">",
            threshold=1,
            action_type="downlink",
        )


def test_rule_create_rejects_non_finite_threshold():
    with pytest.raises(ValidationError):
        RuleCreate(
            application_id=uuid4(),
            sensor_field="temp",
            operator=">",
            threshold=math.nan,
            action_type="downlink",
        )
