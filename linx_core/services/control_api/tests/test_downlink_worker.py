from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from linx_shared.core.exceptions import ExternalServiceError
from linx_shared.models.application import Application
from linx_shared.models.tenant import Tenant

from control_api.downlink_worker import DownlinkRetryWorker
from control_api.models import DownlinkQueue
from control_api.providers.base import ProviderUnsupportedOperation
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
