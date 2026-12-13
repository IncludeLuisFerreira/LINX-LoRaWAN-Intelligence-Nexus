import ast
import inspect
import math

import pytest

from telemetry_consumer import rules_engine
from telemetry_consumer.rules_engine import (
    ALLOWED_OPERATORS,
    Rule,
    RuleError,
    RulesEngine,
    coerce_number,
    extract_value,
    normalize_operator,
)


def make_rule(**overrides):
    data = {
        "id": "rule-1",
        "app_id": "app-abc123",
        "sensor_field": "temperature",
        "operator": ">",
        "threshold": 40.0,
        "action_type": "notification",
    }
    data.update(overrides)
    return Rule(**data)


ENVELOPE_ARGS = {
    "app_id": "app-abc123",
    "dev_eui": "dev1",
    "payload": {"temperature": 55.0},
}


@pytest.mark.parametrize(
    ("operator", "value", "threshold", "expected"),
    [
        (">", 41.0, 40.0, True),
        (">", 40.0, 40.0, False),
        (">=", 40.0, 40.0, True),
        (">=", 39.9, 40.0, False),
        ("<", 39.9, 40.0, True),
        ("<", 40.0, 40.0, False),
        ("<=", 40.0, 40.0, True),
        ("==", 40.0, 40.0, True),
        ("==", 40.1, 40.0, False),
        ("!=", 40.0, 40.0, False),
        ("!=", 41.0, 40.0, True),
    ],
)
def test_evaluate_operators(operator, value, threshold, expected):
    engine = RulesEngine()
    rule = make_rule(operator=operator, threshold=threshold)
    assert engine.evaluate(rule, {"temperature": value}) is expected


def test_temperature_above_threshold_violates():
    engine = RulesEngine()
    violations = engine.evaluate_all([make_rule()], **ENVELOPE_ARGS)
    assert len(violations) == 1
    violation = violations[0]
    assert violation.rule_id == "rule-1"
    assert violation.app_id == "app-abc123"
    assert violation.dev_eui == "dev1"
    assert violation.sensor_field == "temperature"
    assert violation.operator == ">"
    assert violation.threshold == 40.0
    assert violation.value == 55.0
    assert violation.action_type == "notification"


def test_missing_field_is_not_a_violation():
    engine = RulesEngine()
    assert engine.evaluate(make_rule(), {"humidity": 80}) is False


def test_nested_payload_is_not_supported_in_this_cycle():
    engine = RulesEngine()
    payload = {"data": {"temperature": 55.0}}
    assert engine.evaluate(make_rule(), payload) is False


@pytest.mark.parametrize(
    "value", ["quente", "", None, True, False, [], {}, object()]
)
def test_non_numeric_values_are_not_violations(value):
    engine = RulesEngine()
    assert engine.evaluate(make_rule(), {"temperature": value}) is False


def test_numeric_string_is_accepted():
    engine = RulesEngine()
    violation = engine.evaluate(make_rule(), {"temperature": "41.5"})
    assert violation is True


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
def test_non_finite_values_are_rejected(value):
    engine = RulesEngine()
    assert engine.evaluate(make_rule(), {"temperature": value}) is False


def test_operator_outside_whitelist_is_counted_as_error():
    engine = RulesEngine()
    rule = make_rule(operator="or 1 or")
    violations = engine.evaluate_all([rule], **ENVELOPE_ARGS)
    assert violations == []
    assert engine.stats.errors == 1
    assert engine.stats.violations == 0


def test_operator_whitelist_is_closed():
    assert set(ALLOWED_OPERATORS) == {"==", "!=", ">=", "<=", ">", "<"}


@pytest.mark.parametrize("operator", ["=", "=>", "", " is ", "in"])
def test_normalize_operator_rejects_unknown_operators(operator):
    with pytest.raises(RuleError):
        normalize_operator(operator)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (1, 1.0),
        ("2.5", 2.5),
        (" 3 ", 3.0),
        (True, None),
        ("", None),
        ("abc", None),
        (None, None),
        (math.nan, None),
        (math.inf, None),
        (10**400, None),
        ("1e400", None),
        ([], None),
    ],
)
def test_coerce_number(value, expected):
    assert coerce_number(value) == expected


def test_extract_value_requires_mapping_payload():
    assert extract_value(None, "temperature") is None
    assert extract_value({"temperature": 1}, "temperature") == 1.0


def test_payload_cannot_inject_code():
    engine = RulesEngine()
    rule = make_rule()
    payload = {"temperature": "__import__('os').system('echo pwned')"}
    assert engine.evaluate(rule, payload) is False

    hostile_field = make_rule(
        sensor_field="temperature); __import__('os').system('cat /etc/passwd"
    )
    assert engine.evaluate(hostile_field, {"temperature": 55.0}) is False


def test_foreign_app_rule_is_ignored():
    engine = RulesEngine()
    rule = make_rule(app_id="app-other")
    violations = engine.evaluate_all([rule], **ENVELOPE_ARGS)
    assert violations == []
    assert engine.stats.rejected == 1
    assert engine.stats.evaluated == 0


def test_bad_rule_does_not_block_the_next_rule():
    engine = RulesEngine()
    rules = [
        make_rule(id="bad", operator="??"),
        make_rule(id="good"),
    ]
    violations = engine.evaluate_all(rules, **ENVELOPE_ARGS)
    assert [violation.rule_id for violation in violations] == ["good"]
    assert engine.stats.errors == 1
    assert engine.stats.violations == 1


def test_stats_snapshot_counts_everything():
    engine = RulesEngine()
    engine.evaluate_all(
        [make_rule(), make_rule(app_id="app-other")],
        **ENVELOPE_ARGS,
    )
    snapshot = engine.stats.snapshot()
    assert snapshot == {
        "evaluated": 1,
        "violations": 1,
        "errors": 0,
        "rejected": 1,
    }


def test_engine_does_not_leak_symbols_between_events():
    engine = RulesEngine()
    rule = make_rule()
    assert engine.evaluate(rule, {"temperature": 55.0}) is True
    assert engine.evaluate(rule, {"temperature": 10.0}) is False
    symtable = engine._interpreter.symtable
    assert "value" not in symtable
    assert "threshold" not in symtable


def test_rules_engine_never_calls_native_eval():
    tree = ast.parse(inspect.getsource(rules_engine))
    called = {
        node.func.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    assert "eval" not in called
    assert "exec" not in called
