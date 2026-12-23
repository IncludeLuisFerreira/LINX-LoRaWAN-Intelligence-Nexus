from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from linx_shared.core.exceptions import ExternalServiceError
from linx_shared.models.application import Application
from linx_shared.models.network_connection import NetworkConnection
from linx_shared.models.tenant import Tenant
from sqlalchemy import select

from control_api.downlink_worker import DownlinkRetryWorker
from control_api.models import DownlinkQueue
from control_api.providers.base import (
    ProviderPermanentError,
    ProviderUnsupportedOperation,
    ProviderValidationError,
)
from tests.fakes import FakeChirpStackClient

FIXED = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
DEV_EUI = "1122334455667788"
PAYLOAD = b"\x00\x01\xff"


@pytest.fixture
def chirpstack():
    return FakeChirpStackClient()


@pytest.fixture
def queued(db_session):
    tenant = Tenant(id=uuid4(), name="ACME")
    application = Application(id=uuid4(), tenant_id=tenant.id, name="Fábrica")
    db_session.add_all([tenant, application])
    db_session.commit()
    row = DownlinkQueue(
        tenant_id=tenant.id,
        application_id=application.id,
        dev_eui=DEV_EUI,
        payload=PAYLOAD,
        f_port=10,
        confirmed=True,
        scheduled_at=FIXED - timedelta(minutes=1),
    )
    db_session.add(row)
    db_session.commit()
    db_session.refresh(row)
    return row


def test_deliver_success_marks_sent(db_session, queued, chirpstack):
    worker = DownlinkRetryWorker(
        chirpstack_client=chirpstack,
        session_factory=lambda: db_session,
        max_attempts=3,
        now=lambda: FIXED,
    )
    worker.deliver(queued.id, db_session)
    db_session.refresh(queued)
    assert queued.status == "sent"
    assert queued.sent_at == FIXED
    assert queued.last_error is None
    assert chirpstack.enqueued == [(queued.dev_eui, PAYLOAD, 10, True)]


def test_deliver_failure_keeps_pending_with_backoff(
    db_session, queued, chirpstack
):
    chirpstack.enqueue_error = ExternalServiceError(
        "chirpstack", "enqueue", "boom"
    )
    worker = DownlinkRetryWorker(
        chirpstack_client=chirpstack,
        session_factory=lambda: db_session,
        max_attempts=3,
        backoff_seconds=2.0,
        now=lambda: FIXED,
    )
    worker.deliver(queued.id, db_session)
    db_session.refresh(queued)
    assert queued.status == "pending"
    assert queued.attempts == 1
    assert queued.scheduled_at == FIXED + timedelta(seconds=2)
    assert "boom" in queued.last_error


def test_deliver_failure_at_max_attempts_marks_failed(
    db_session, queued, chirpstack
):
    chirpstack.enqueue_error = ExternalServiceError(
        "chirpstack", "enqueue", "boom"
    )
    worker = DownlinkRetryWorker(
        chirpstack_client=chirpstack,
        session_factory=lambda: db_session,
        max_attempts=1,
        now=lambda: FIXED,
    )
    worker.deliver(queued.id, db_session)
    db_session.refresh(queued)
    assert queued.status == "failed"
    assert queued.attempts == 1
    assert queued.sent_at is None


def test_deliver_unsupported_provider_marks_failed_immediately(
    db_session, queued, monkeypatch
):
    class UnsupportedAdapter:
        def send_downlink(self, *args, **kwargs):
            raise ProviderUnsupportedOperation("no downlinks")

    monkeypatch.setattr(
        "control_api.downlink_worker.get_adapter",
        lambda *args, **kwargs: UnsupportedAdapter(),
    )
    worker = DownlinkRetryWorker(
        chirpstack_client=FakeChirpStackClient(),
        session_factory=lambda: db_session,
        max_attempts=3,
        now=lambda: FIXED,
    )
    worker.deliver(queued.id, db_session)
    db_session.refresh(queued)
    assert queued.status == "failed"
    assert queued.sent_at is None
    assert "no downlinks" in queued.last_error


def test_retry_pending_skips_future_row(db_session, queued, chirpstack):
    queued.scheduled_at = FIXED + timedelta(minutes=5)
    db_session.commit()
    worker = DownlinkRetryWorker(
        chirpstack_client=chirpstack,
        session_factory=lambda: db_session,
        max_attempts=3,
        now=lambda: FIXED,
    )
    assert worker.retry_pending(db_session) == 0
    db_session.refresh(queued)
    assert queued.attempts == 0
    assert chirpstack.enqueued == []


def test_claim_downlink_is_atomic(db_session, queued, chirpstack):
    worker = DownlinkRetryWorker(
        chirpstack_client=chirpstack,
        session_factory=lambda: db_session,
        max_attempts=3,
        claim_ttl_seconds=30,
        now=lambda: FIXED,
    )
    assert worker.claim_downlink(queued.id, db_session) is True
    assert worker.claim_downlink(queued.id, db_session) is False


def test_retry_once_returns_attempted_due_rows(db_session, queued, chirpstack):
    worker = DownlinkRetryWorker(
        chirpstack_client=chirpstack,
        session_factory=lambda: db_session,
        max_attempts=3,
        now=lambda: FIXED,
    )
    assert worker.retry_once() == 1
    assert chirpstack.enqueued == [(DEV_EUI, PAYLOAD, 10, True)]


def _connection(db_session, row, provider_type="ttn"):
    application = db_session.get(Application, row.application_id)
    connection = NetworkConnection(
        id=uuid4(),
        tenant_id=application.tenant_id,
        app_id=application.id,
        name="TTN",
        provider_type=provider_type,
        config_encrypted=None,
        ingest_token_hash=b"x" * 32,
        is_default=True,
        status="active",
    )
    db_session.add(connection)
    db_session.commit()
    return connection


def test_deliver_deleted_non_chirpstack_connection_marks_failed(
    db_session, queued, chirpstack
):
    connection = _connection(db_session, queued, "ttn")
    queued.network_connection_id = connection.id
    queued.provider_type = "ttn"
    db_session.commit()
    db_session.delete(connection)
    db_session.commit()
    db_session.refresh(queued)
    assert queued.network_connection_id is None
    worker = DownlinkRetryWorker(
        chirpstack_client=chirpstack,
        session_factory=lambda: db_session,
        max_attempts=3,
        now=lambda: FIXED,
    )

    worker.deliver(queued.id, db_session)

    db_session.refresh(queued)
    assert queued.status == "failed"
    assert queued.attempts == 1
    assert "connection" in queued.last_error
    assert chirpstack.enqueued == []


def test_deliver_adapter_resolution_error_marks_failed_not_infinite(
    db_session, queued, monkeypatch
):
    def fail(*args, **kwargs):
        raise ValueError("unsupported provider_type: 'bogus'")

    monkeypatch.setattr("control_api.downlink_worker.get_adapter", fail)
    worker = DownlinkRetryWorker(
        chirpstack_client=FakeChirpStackClient(),
        session_factory=lambda: db_session,
        max_attempts=3,
        now=lambda: FIXED,
    )

    worker.deliver(queued.id, db_session)

    db_session.refresh(queued)
    assert queued.status == "failed"
    assert queued.attempts == 1
    assert "unsupported provider_type" in queued.last_error


@pytest.mark.parametrize(
    "error",
    [
        ProviderValidationError("bad provider config"),
        ProviderPermanentError("status 400"),
    ],
)
def test_deliver_permanent_provider_error_marks_failed(
    db_session, queued, monkeypatch, error
):
    class PermanentFailingAdapter:
        def send_downlink(self, *args, **kwargs):
            raise error

    monkeypatch.setattr(
        "control_api.downlink_worker.get_adapter",
        lambda *args, **kwargs: PermanentFailingAdapter(),
    )
    worker = DownlinkRetryWorker(
        chirpstack_client=FakeChirpStackClient(),
        session_factory=lambda: db_session,
        max_attempts=3,
        now=lambda: FIXED,
    )

    worker.deliver(queued.id, db_session)

    db_session.refresh(queued)
    assert queued.status == "failed"
    assert queued.attempts == 1
    assert str(error) in queued.last_error


def test_stale_claim_token_cannot_deliver_after_lease_takeover(
    db_session, queued, chirpstack
):
    worker_a = DownlinkRetryWorker(
        chirpstack_client=chirpstack,
        session_factory=lambda: db_session,
        max_attempts=3,
        claim_ttl_seconds=30,
        now=lambda: FIXED,
    )
    worker_b = DownlinkRetryWorker(
        chirpstack_client=chirpstack,
        session_factory=lambda: db_session,
        max_attempts=3,
        claim_ttl_seconds=30,
        now=lambda: FIXED,
    )
    assert worker_a.claim_downlink(queued.id, db_session) is True
    queued.scheduled_at = FIXED - timedelta(seconds=1)
    db_session.commit()
    assert worker_b.claim_downlink(queued.id, db_session) is True

    worker_a.deliver(queued.id, db_session)
    db_session.refresh(queued)
    assert queued.status == "pending"
    assert chirpstack.enqueued == []

    worker_b.deliver(queued.id, db_session)
    db_session.refresh(queued)
    assert queued.status == "sent"
    assert chirpstack.enqueued == [(DEV_EUI, PAYLOAD, 10, True)]


def test_retry_pending_marks_exhausted_rows_failed(
    db_session, queued, chirpstack
):
    queued.attempts = 3
    queued.scheduled_at = FIXED - timedelta(minutes=1)
    db_session.commit()
    worker = DownlinkRetryWorker(
        chirpstack_client=chirpstack,
        session_factory=lambda: db_session,
        max_attempts=3,
        now=lambda: FIXED,
    )

    assert worker.retry_pending(db_session) == 0

    db_session.refresh(queued)
    assert queued.status == "failed"
    assert "max attempts" in queued.last_error
    assert worker.claim_downlink(queued.id, db_session) is False
    assert chirpstack.enqueued == []


def test_retry_pending_cycles_until_max_attempts(
    db_session, queued, chirpstack
):
    queued.attempts = 1
    queued.scheduled_at = FIXED - timedelta(minutes=1)
    db_session.commit()
    chirpstack.enqueue_error = ExternalServiceError(
        "chirpstack", "enqueue", "boom"
    )
    worker = DownlinkRetryWorker(
        chirpstack_client=chirpstack,
        session_factory=lambda: db_session,
        max_attempts=3,
        backoff_seconds=2.0,
        now=lambda: FIXED,
    )

    assert worker.retry_pending(db_session) == 1
    db_session.refresh(queued)
    assert queued.status == "pending"
    assert queued.attempts == 2
    assert queued.scheduled_at == FIXED + timedelta(seconds=4)

    queued.scheduled_at = FIXED - timedelta(seconds=1)
    db_session.commit()
    assert worker.retry_pending(db_session) == 1
    db_session.refresh(queued)
    assert queued.status == "failed"
    assert queued.attempts == 3


def test_worker_backoff_caps_large_attempt_counts():
    worker = DownlinkRetryWorker(
        backoff_seconds=2.0,
        backoff_max_seconds=30.0,
    )

    assert worker._backoff(10_000) == timedelta(seconds=30)


def test_retry_pending_deletes_expired_terminal_rows(
    db_session, queued, chirpstack
):
    queued.scheduled_at = FIXED + timedelta(days=1)
    db_session.commit()
    old_sent = DownlinkQueue(
        tenant_id=queued.tenant_id,
        application_id=queued.application_id,
        dev_eui=DEV_EUI,
        payload=PAYLOAD,
        f_port=7,
        confirmed=False,
        status="sent",
        attempts=1,
        scheduled_at=FIXED - timedelta(days=9),
        sent_at=FIXED - timedelta(days=9),
        created_at=FIXED - timedelta(days=9),
    )
    recent_sent = DownlinkQueue(
        tenant_id=queued.tenant_id,
        application_id=queued.application_id,
        dev_eui=DEV_EUI,
        payload=PAYLOAD,
        f_port=7,
        confirmed=False,
        status="sent",
        attempts=1,
        scheduled_at=FIXED - timedelta(days=1),
        sent_at=FIXED - timedelta(days=1),
        created_at=FIXED - timedelta(days=1),
    )
    old_pending = DownlinkQueue(
        tenant_id=queued.tenant_id,
        application_id=queued.application_id,
        dev_eui=DEV_EUI,
        payload=PAYLOAD,
        f_port=7,
        confirmed=False,
        status="pending",
        attempts=0,
        scheduled_at=FIXED + timedelta(days=1),
        created_at=FIXED - timedelta(days=9),
    )
    late_sent = DownlinkQueue(
        tenant_id=queued.tenant_id,
        application_id=queued.application_id,
        dev_eui=DEV_EUI,
        payload=PAYLOAD,
        f_port=7,
        confirmed=False,
        status="sent",
        attempts=1,
        scheduled_at=FIXED,
        sent_at=FIXED,
        created_at=FIXED - timedelta(days=9),
    )
    db_session.add_all([old_sent, recent_sent, old_pending, late_sent])
    db_session.commit()
    old_sent_id = old_sent.id
    recent_sent_id = recent_sent.id
    old_pending_id = old_pending.id
    late_sent_id = late_sent.id
    worker = DownlinkRetryWorker(
        chirpstack_client=chirpstack,
        session_factory=lambda: db_session,
        max_attempts=3,
        retention_seconds=7 * 24 * 3600,
        now=lambda: FIXED,
    )

    assert worker.retry_pending(db_session) == 0

    db_session.expire_all()
    remaining = set(db_session.scalars(select(DownlinkQueue.id)).all())
    assert old_sent_id not in remaining
    assert recent_sent_id in remaining
    assert old_pending_id in remaining
    assert late_sent_id in remaining


def test_retry_pending_respects_stop_between_rows(
    db_session, queued, chirpstack
):
    worker = DownlinkRetryWorker(
        chirpstack_client=chirpstack,
        session_factory=lambda: db_session,
        max_attempts=3,
        now=lambda: FIXED,
    )

    assert worker.retry_pending(db_session, should_stop=lambda: True) == 0
    assert chirpstack.enqueued == []


def test_retry_pending_bounds_batch_per_application(
    db_session, queued, chirpstack
):
    application = db_session.get(Application, queued.application_id)
    other = Application(
        id=uuid4(), tenant_id=application.tenant_id, name="Outra"
    )
    db_session.add(other)
    db_session.commit()
    rows = [
        DownlinkQueue(
            tenant_id=queued.tenant_id,
            application_id=queued.application_id,
            dev_eui=DEV_EUI,
            payload=PAYLOAD,
            f_port=10,
            confirmed=False,
            scheduled_at=FIXED - timedelta(minutes=1),
        )
        for _ in range(11)
    ]
    rows.append(
        DownlinkQueue(
            tenant_id=queued.tenant_id,
            application_id=other.id,
            dev_eui=DEV_EUI,
            payload=PAYLOAD,
            f_port=10,
            confirmed=False,
            scheduled_at=FIXED - timedelta(minutes=1),
        )
    )
    db_session.add_all(rows)
    db_session.commit()
    worker = DownlinkRetryWorker(
        chirpstack_client=chirpstack,
        session_factory=lambda: db_session,
        max_attempts=3,
        now=lambda: FIXED,
    )

    assert worker.retry_pending(db_session) == 11

    remaining = db_session.scalars(
        select(DownlinkQueue).where(DownlinkQueue.status == "pending")
    ).all()
    assert len(remaining) == 2
    assert {row.application_id for row in remaining} == {application.id}


def test_retry_pending_stops_between_rows(db_session, queued, chirpstack):
    second = DownlinkQueue(
        tenant_id=queued.tenant_id,
        application_id=queued.application_id,
        dev_eui=DEV_EUI,
        payload=PAYLOAD,
        f_port=10,
        confirmed=False,
        scheduled_at=FIXED - timedelta(seconds=30),
    )
    db_session.add(second)
    db_session.commit()
    states = [False, False, True]

    def should_stop():
        return states.pop(0) if states else True

    worker = DownlinkRetryWorker(
        chirpstack_client=chirpstack,
        session_factory=lambda: db_session,
        max_attempts=3,
        now=lambda: FIXED,
    )

    assert worker.retry_pending(db_session, should_stop=should_stop) == 1
    assert len(chirpstack.enqueued) == 1
    db_session.refresh(second)
    assert second.status == "pending"
