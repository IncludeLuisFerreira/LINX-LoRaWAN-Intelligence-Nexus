import pytest

from telemetry_consumer.rules_repository import (
    RULES_QUERY,
    RulesRepository,
    load_rules,
    row_to_rule,
)

ROW = {
    "id": "11111111-1111-1111-1111-111111111111",
    "app_id": "app-abc123",
    "sensor_field": "temperature",
    "operator": ">",
    "threshold": 40.0,
    "action_type": "notification",
}


class FakePool:
    def __init__(self, rows=(), error=None):
        self.rows = list(rows)
        self.error = error
        self.calls = 0
        self.args = []

    def acquire(self):
        pool = self

        class _Connection:
            async def fetch(self, query, *args):
                pool.calls += 1
                pool.args.append(args)
                if pool.error is not None:
                    raise pool.error
                return pool.rows

        class _Context:
            async def __aenter__(self):
                return _Connection()

            async def __aexit__(self, *exc):
                return False

        return _Context()


class FakeClock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


async def test_load_rules_maps_rows():
    pool = FakePool([ROW])
    rules = await load_rules(pool, "app-abc123")
    assert len(rules) == 1
    assert rules[0].id == ROW["id"]
    assert rules[0].sensor_field == "temperature"
    assert rules[0].operator == ">"
    assert rules[0].threshold == 40.0
    assert pool.args == [("app-abc123",)]


def test_query_filters_by_app_id():
    assert "WHERE app_id = $1" in RULES_QUERY


def test_row_to_rule_rejects_invalid_operator():
    assert row_to_rule({**ROW, "operator": "or 1 or"}) is None


def test_row_to_rule_rejects_non_numeric_threshold():
    assert row_to_rule({**ROW, "threshold": "quente"}) is None


def test_row_to_rule_rejects_missing_columns():
    incomplete = {"id": "x", "app_id": "app-abc123"}
    assert row_to_rule(incomplete) is None


async def test_rules_for_caches_within_ttl():
    clock = FakeClock()
    pool = FakePool([ROW])
    repository = RulesRepository(refresh_seconds=30, clock=clock)

    assert len(await repository.rules_for(pool, "app-abc123")) == 1
    clock.advance(10)
    assert len(await repository.rules_for(pool, "app-abc123")) == 1
    assert pool.calls == 1


async def test_rules_for_refreshes_after_ttl():
    clock = FakeClock()
    pool = FakePool([ROW])
    repository = RulesRepository(refresh_seconds=30, clock=clock)

    await repository.rules_for(pool, "app-abc123")
    clock.advance(31)
    await repository.rules_for(pool, "app-abc123")
    assert pool.calls == 2


async def test_rules_for_returns_empty_when_table_is_missing():
    clock = FakeClock()
    pool = FakePool(error=RuntimeError('relation "rules" does not exist'))
    repository = RulesRepository(failure_backoff_seconds=5, clock=clock)
    assert await repository.rules_for(pool, "app-abc123") == []
    # Dentro da janela de backoff não há nova consulta ao banco.
    clock.advance(1)
    assert await repository.rules_for(pool, "app-abc123") == []
    assert pool.calls == 1


async def test_failure_keeps_cached_rules_and_backs_off():
    clock = FakeClock()
    pool = FakePool([ROW])
    repository = RulesRepository(
        refresh_seconds=30, failure_backoff_seconds=5, clock=clock
    )
    first = await repository.rules_for(pool, "app-abc123")
    assert len(first) == 1

    pool.error = RuntimeError("db down")
    clock.advance(31)
    cached = await repository.rules_for(pool, "app-abc123")
    assert [rule.id for rule in cached] == [ROW["id"]]
    calls_after_failure = pool.calls

    clock.advance(1)
    again = await repository.rules_for(pool, "app-abc123")
    assert [rule.id for rule in again] == [ROW["id"]]
    assert pool.calls == calls_after_failure


async def test_failure_for_another_app_does_not_return_foreign_cache():
    clock = FakeClock()
    pool = FakePool([ROW])
    repository = RulesRepository(clock=clock)
    await repository.rules_for(pool, "app-abc123")

    pool.error = RuntimeError("db down")
    assert await repository.rules_for(pool, "app-other") == []
    assert repository.cached[0].app_id == "app-abc123"


async def test_invalidate_forces_reload():
    clock = FakeClock()
    pool = FakePool([ROW])
    repository = RulesRepository(refresh_seconds=30, clock=clock)

    await repository.rules_for(pool, "app-abc123")
    repository.invalidate()
    await repository.rules_for(pool, "app-abc123")
    assert pool.calls == 2


async def test_empty_result_is_cached_until_ttl():
    clock = FakeClock()
    pool = FakePool([])
    repository = RulesRepository(refresh_seconds=30, clock=clock)

    assert await repository.rules_for(pool, "app-abc123") == []
    await repository.rules_for(pool, "app-abc123")
    assert pool.calls == 1


async def test_invalid_rows_are_skipped():
    pool = FakePool([ROW, {**ROW, "id": "bad", "operator": "??"}])
    repository = RulesRepository(clock=FakeClock())
    rules = await repository.rules_for(pool, "app-abc123")
    assert [rule.id for rule in rules] == [ROW["id"]]


@pytest.mark.parametrize("refresh", [0.0, 1.0])
async def test_refresh_seconds_is_used_as_given(refresh):
    clock = FakeClock()
    pool = FakePool([ROW])
    repository = RulesRepository(refresh_seconds=refresh, clock=clock)
    await repository.rules_for(pool, "app-abc123")
    clock.advance(1)
    await repository.rules_for(pool, "app-abc123")
    assert pool.calls == (1 if refresh > 1 else 2)
