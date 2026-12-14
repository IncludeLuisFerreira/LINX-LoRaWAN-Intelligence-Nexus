"""Wiring do executor de retries de boards (#TBD)."""

from datetime import datetime, timezone

from telemetry_edge.board_dispatch import BoardRetryExecutor
from telemetry_edge.board_retry import BoardRetryEntry

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)


def _entry():
    return BoardRetryEntry(
        "11111111-1111-4111-8111-111111111111",
        "22222222-2222-4222-8222-222222222222",
        "aabbcc",
        [],
        NOW,
    )


class FakeRetryQueue:
    def __init__(self, entries):
        self.entries = entries

    async def drain_due(self, *, now=None, limit=50):
        return list(self.entries)


class FakeDispatcher:
    def __init__(self, results, error_on_first=False):
        self.results = list(results)
        self.error_on_first = error_on_first
        self.entries = []

    async def redeliver(self, entry):
        self.entries.append(entry)
        if self.error_on_first and len(self.entries) == 1:
            raise RuntimeError("boom")
        return self.results.pop(0) if self.results else 1


async def test_retry_executor_redelivers_due_entry():
    entry = _entry()
    queue = FakeRetryQueue([entry])
    dispatcher = FakeDispatcher([1])
    executor = BoardRetryExecutor(queue, dispatcher, batch_size=10)

    assert await executor.run_once() == 1
    assert dispatcher.entries == [entry]


async def test_executor_isolates_failures():
    queue = FakeRetryQueue([_entry(), _entry()])
    dispatcher = FakeDispatcher([1], error_on_first=True)
    executor = BoardRetryExecutor(queue, dispatcher, batch_size=10)

    assert await executor.run_once() == 1
    assert len(dispatcher.entries) == 2


def test_missing_encryption_key_is_logged(caplog):
    from telemetry_edge.board_repository import SqlAlchemyBoardRepository

    repo = SqlAlchemyBoardRepository(
        "postgresql+psycopg://u:p@localhost/db", encryption_key=""
    )
    with caplog.at_level("ERROR"):
        assert repo._load_key() is None
    assert "board.encryption_key_missing" in caplog.text
