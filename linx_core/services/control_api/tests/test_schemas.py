import base64
import math
from uuid import uuid4

import pytest
from pydantic import ValidationError

import control_api.schemas as schemas
from control_api.schemas import DownlinkCreate, RuleCreate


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


def test_downlink_payload_is_decoded_only_once(monkeypatch):
    calls: list[str] = []
    original_b64decode = schemas.base64.b64decode

    def spy(value: str, *args, **kwargs):
        calls.append(value)
        return original_b64decode(value, *args, **kwargs)

    monkeypatch.setattr(schemas.base64, "b64decode", spy)
    payload = DownlinkCreate(
        dev_eui="aabbccddeeff0011",
        payload="AQID",
    )

    assert payload.decoded_payload() == b"\x01\x02\x03"
    assert calls == ["AQID"]


@pytest.mark.parametrize("payload", ["not base64!", "AQ ID", ""])
def test_downlink_rejects_invalid_or_empty_payload(payload):
    with pytest.raises(ValidationError):
        DownlinkCreate(
            dev_eui="aabbccddeeff0011",
            payload=payload,
        )


def test_downlink_rejects_payload_over_limit():
    oversized = base64.b64encode(b"a" * 243).decode()

    with pytest.raises(ValidationError):
        DownlinkCreate(
            dev_eui="aabbccddeeff0011",
            payload=oversized,
        )
