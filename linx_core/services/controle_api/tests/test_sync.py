from datetime import datetime, timedelta, timezone
from uuid import uuid4

from linx_shared.models.application import Application
from linx_shared.models.tenant import Tenant

from controle_api.grpc_client import RuleSyncError
from controle_api.models import Rule
from controle_api.sync import RuleSyncService


class FakeClient:
    def __init__(self, errors=None):
        self.errors = list(errors or [])
        self.calls = []

    def sync(self, rule, db):
        self.calls.append(rule.id)
        if self.errors:
            raise RuleSyncError(self.errors.pop(0))


class RaisingClient:
    def __init__(self, error):
        self.error = error
        self.calls = []

    def sync(self, rule, db):
        self.calls.append(rule.id)
        raise self.error


def _rule(db_session):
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
    return rule


def test_claim_rule_is_atomic(db_session):
    rule = _rule(db_session)
    service = RuleSyncService(
        client=FakeClient(), max_attempts=5, claim_ttl_seconds=30
    )
    assert service.claim_rule(rule.id, db_session) is True
    db_session.refresh(rule)
    assert rule.next_sync_attempt_at is not None
    assert service.claim_rule(rule.id, db_session) is False


def test_sync_success_marks_synced(db_session):
    rule = _rule(db_session)
    service = RuleSyncService(client=FakeClient(), max_attempts=5)
    result = service.sync_rule(rule.id, db_session)
    assert result.sync_status == "synced"
    assert result.sync_attempts == 1
    assert result.synced_at is not None
    assert result.last_sync_error is None


def test_sync_failure_keeps_rule_pending_for_retry(db_session):
    rule = _rule(db_session)
    service = RuleSyncService(
        client=FakeClient(["gRPC indisponível"]),
        max_attempts=5,
        backoff_seconds=10,
    )
    result = service.sync_rule(rule.id, db_session)
    assert result.sync_status == "pending"
    assert result.sync_attempts == 1
    assert result.last_sync_error == "gRPC indisponível"
    assert result.next_sync_attempt_at is not None


def test_sync_unexpected_error_keeps_pending(db_session):
    rule = _rule(db_session)
    client = RaisingClient(ValueError("bad target"))
    service = RuleSyncService(client=client, max_attempts=5)
    result = service.sync_rule(rule.id, db_session)
    assert result.sync_status == "pending"
    assert result.sync_attempts == 1
    assert result.last_sync_error == "bad target"
    assert client.calls == [rule.id]


def test_sync_rule_skips_already_synced(db_session):
    rule = _rule(db_session)
    rule.sync_status = "synced"
    rule.sync_attempts = 1
    db_session.commit()
    client = FakeClient()
    service = RuleSyncService(client=client, max_attempts=5)
    result = service.sync_rule(rule.id, db_session)
    assert result.sync_status == "synced"
    assert result.sync_attempts == 1
    assert client.calls == []


def test_sync_exhaustion_marks_failed(db_session):
    rule = _rule(db_session)
    service = RuleSyncService(
        client=FakeClient(["erro"] * 2),
        max_attempts=1,
        backoff_seconds=10,
    )
    result = service.sync_rule(rule.id, db_session)
    assert result.sync_status == "failed"
    assert result.next_sync_attempt_at is None


def test_retry_pending_picks_null_next_attempt(db_session):
    rule = _rule(db_session)
    rule.sync_status = "pending"
    rule.sync_attempts = 1
    rule.next_sync_attempt_at = None
    db_session.commit()

    service = RuleSyncService(client=FakeClient(), max_attempts=5)
    assert service.retry_pending(db_session) == 1
    db_session.refresh(rule)
    assert rule.sync_status == "synced"


def test_retry_pending_skips_future_attempt(db_session):
    rule = _rule(db_session)
    rule.sync_status = "pending"
    rule.sync_attempts = 1
    rule.next_sync_attempt_at = datetime.now(timezone.utc) + timedelta(hours=1)
    db_session.commit()

    service = RuleSyncService(client=FakeClient(), max_attempts=5)
    assert service.retry_pending(db_session) == 0
