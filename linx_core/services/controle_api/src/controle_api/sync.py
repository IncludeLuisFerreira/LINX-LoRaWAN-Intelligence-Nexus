import asyncio
import logging
from datetime import datetime, timedelta, timezone
from uuid import UUID

from linx_shared.db.base import SessionLocal
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from controle_api.config import settings
from controle_api.grpc_client import RuleSyncClient
from controle_api.models import Rule

logger = logging.getLogger(__name__)


class RuleSyncService:
    def __init__(
        self,
        client: RuleSyncClient | None = None,
        session_factory=SessionLocal,
        max_attempts: int | None = None,
        backoff_seconds: float | None = None,
        backoff_max_seconds: float | None = None,
        now=None,
    ) -> None:
        self._client = client or RuleSyncClient()
        self._session_factory = session_factory
        self._max_attempts = max_attempts or settings.rule_sync_max_attempts
        self._backoff_seconds = (
            backoff_seconds
            if backoff_seconds is not None
            else settings.rule_sync_backoff_seconds
        )
        self._backoff_max_seconds = (
            backoff_max_seconds
            if backoff_max_seconds is not None
            else settings.rule_sync_backoff_max_seconds
        )
        self._now = now or (lambda: datetime.now(timezone.utc))

    def _backoff(self, attempts: int) -> timedelta:
        seconds = min(
            self._backoff_seconds * (2 ** max(attempts - 1, 0)),
            self._backoff_max_seconds,
        )
        return timedelta(seconds=seconds)

    def sync_rule(self, rule_id: UUID, session: Session) -> Rule:
        rule = session.get(Rule, rule_id)
        if rule is None:
            raise LookupError(f"rule {rule_id} not found")
        # A tentativa imediata do POST e o loop de retry podem disputar a
        # mesma regra. Nunca regride um estado terminal para pending/failed.
        if rule.sync_status != "pending":
            return rule
        rule.sync_attempts += 1
        try:
            self._client.sync(rule, session)
        except Exception as exc:
            now = self._now()
            rule.last_sync_error = str(exc)[:2000]
            if rule.sync_attempts >= self._max_attempts:
                rule.sync_status = "failed"
                rule.next_sync_attempt_at = None
                logger.error(
                    "rule sync exhausted rule_id=%s attempts=%s error=%s",
                    rule.id,
                    rule.sync_attempts,
                    exc,
                )
            else:
                rule.sync_status = "pending"
                rule.next_sync_attempt_at = now + self._backoff(
                    rule.sync_attempts
                )
                logger.warning(
                    "rule sync failed; retry scheduled rule_id=%s "
                    "attempts=%s next=%s error=%s",
                    rule.id,
                    rule.sync_attempts,
                    rule.next_sync_attempt_at,
                    exc,
                )
            session.commit()
            session.refresh(rule)
            return rule

        rule.sync_status = "synced"
        rule.synced_at = self._now()
        rule.last_sync_error = None
        rule.next_sync_attempt_at = None
        session.commit()
        session.refresh(rule)
        logger.info(
            "rule synced rule_id=%s attempts=%s",
            rule.id,
            rule.sync_attempts,
        )
        return rule

    def retry_pending(self, session: Session) -> int:
        due = or_(
            Rule.next_sync_attempt_at.is_(None),
            Rule.next_sync_attempt_at <= self._now(),
        )
        due_ids = session.scalars(
            select(Rule.id)
            .where(
                Rule.sync_status == "pending",
                Rule.sync_attempts < self._max_attempts,
                due,
            )
            .order_by(Rule.created_at)
            .limit(100)
        ).all()
        attempted = 0
        for rule_id in due_ids:
            # Lock por regra: o commit de uma não libera o lote inteiro e
            # outro worker não pega a mesma regra.
            rule = session.scalar(
                select(Rule)
                .where(
                    Rule.id == rule_id,
                    Rule.sync_status == "pending",
                    Rule.sync_attempts < self._max_attempts,
                    due,
                )
                .with_for_update(skip_locked=True)
            )
            if rule is None:
                continue
            try:
                self.sync_rule(rule.id, session)
                attempted += 1
            except Exception:
                logger.exception("rule retry crashed rule_id=%s", rule.id)
                session.rollback()
        return attempted

    def retry_once(self) -> int:
        with self._session_factory() as session:
            return self.retry_pending(session)

    async def run_forever(self, stop_event: asyncio.Event) -> None:
        while not stop_event.is_set():
            try:
                await asyncio.to_thread(self.retry_once)
            except Exception:
                logger.exception("rule sync loop cycle failed")
            try:
                await asyncio.wait_for(
                    stop_event.wait(),
                    timeout=settings.rule_sync_interval_seconds,
                )
            except TimeoutError:
                continue
