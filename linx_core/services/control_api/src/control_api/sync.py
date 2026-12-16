import asyncio
import logging
from datetime import datetime, timedelta, timezone
from uuid import UUID

from linx_shared.db.base import SessionLocal
from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from control_api.config import settings
from control_api.grpc_client import RuleSyncClient
from control_api.models import Rule, RuleDeletion

logger = logging.getLogger(__name__)


class RuleSyncService:
    def __init__(
        self,
        client: RuleSyncClient | None = None,
        session_factory=SessionLocal,
        max_attempts: int | None = None,
        backoff_seconds: float | None = None,
        backoff_max_seconds: float | None = None,
        claim_ttl_seconds: float | None = None,
        now=None,
    ) -> None:
        self._client = client or RuleSyncClient()
        self._session_factory = session_factory
        self._max_attempts = (
            max_attempts
            if max_attempts is not None
            else settings.rule_sync_max_attempts
        )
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
        self._claim_ttl_seconds = (
            claim_ttl_seconds
            if claim_ttl_seconds is not None
            else settings.rule_sync_claim_ttl_seconds
        )
        self._now = now or (lambda: datetime.now(timezone.utc))

    def claim_rule(self, rule_id: UUID, session: Session) -> bool:
        """Reserva atômica de uma regra pendente para um único emissor.

        O POST e o worker disputam a mesma regra; o UPDATE condicional
        garante que só um deles faça o SyncRule. Se o processo cair depois
        do claim, o worker retoma quando o TTL vencer.
        """
        now = self._now()
        claimed_id = session.scalar(
            update(Rule)
            .where(
                Rule.id == rule_id,
                Rule.sync_status == "pending",
                or_(
                    Rule.next_sync_attempt_at.is_(None),
                    Rule.next_sync_attempt_at <= now,
                ),
            )
            .values(
                next_sync_attempt_at=now
                + timedelta(seconds=self._claim_ttl_seconds)
            )
            .returning(Rule.id)
            .execution_options(synchronize_session=False)
        )
        session.commit()
        return claimed_id is not None

    def _backoff(self, attempts: int) -> timedelta:
        seconds = min(
            self._backoff_seconds * (2 ** max(attempts - 1, 0)),
            self._backoff_max_seconds,
        )
        return timedelta(seconds=seconds)

    def sync_rule(self, rule_id: UUID, session: Session) -> Rule:
        # Lock da linha até o RPC/commit: impede que um DELETE concorrente
        # envie DeleteRule antes deste SyncRule chegar ao agente.
        rule = session.scalar(
            select(Rule).where(Rule.id == rule_id).with_for_update()
        )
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

    def claim_deletion(self, deletion_id: UUID, session: Session) -> bool:
        """Reserva atômica de uma exclusão pendente para um único emissor."""
        now = self._now()
        claimed_id = session.scalar(
            update(RuleDeletion)
            .where(
                RuleDeletion.id == deletion_id,
                RuleDeletion.attempts < self._max_attempts,
                or_(
                    RuleDeletion.next_attempt_at.is_(None),
                    RuleDeletion.next_attempt_at <= now,
                ),
            )
            .values(
                next_attempt_at=now
                + timedelta(seconds=self._claim_ttl_seconds)
            )
            .returning(RuleDeletion.id)
            .execution_options(synchronize_session=False)
        )
        session.commit()
        return claimed_id is not None

    def sync_deletion(self, deletion_id: UUID, session: Session) -> bool:
        """Envia ``DeleteRule``; remove o outbox ao confirmar.

        Retorna ``True`` quando a exclusão remota foi confirmada. Enquanto
        houver tentativas, a linha permanece para o worker tentar de novo.
        """
        deletion = session.get(RuleDeletion, deletion_id)
        if deletion is None:
            return False
        if deletion.attempts >= self._max_attempts:
            return False
        deletion.attempts += 1
        try:
            self._client.delete(
                deletion.rule_id, deletion.application_id, session
            )
        except Exception as exc:
            deletion.last_error = str(exc)[:2000]
            if deletion.attempts >= self._max_attempts:
                deletion.next_attempt_at = None
                logger.error(
                    "rule deletion exhausted rule_id=%s attempts=%s "
                    "error=%s",
                    deletion.rule_id,
                    deletion.attempts,
                    exc,
                )
            else:
                deletion.next_attempt_at = self._now() + self._backoff(
                    deletion.attempts
                )
                logger.warning(
                    "rule deletion failed; retry scheduled rule_id=%s "
                    "attempts=%s next=%s error=%s",
                    deletion.rule_id,
                    deletion.attempts,
                    deletion.next_attempt_at,
                    exc,
                )
            session.commit()
            return False

        session.delete(deletion)
        session.commit()
        logger.info(
            "rule deletion synced rule_id=%s attempts=%s",
            deletion.rule_id,
            deletion.attempts,
        )
        return True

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
            if not self.claim_rule(rule_id, session):
                continue
            try:
                self.sync_rule(rule_id, session)
                attempted += 1
            except Exception:
                logger.exception("rule retry crashed rule_id=%s", rule_id)
                session.rollback()

        deletion_due = or_(
            RuleDeletion.next_attempt_at.is_(None),
            RuleDeletion.next_attempt_at <= self._now(),
        )
        deletion_ids = session.scalars(
            select(RuleDeletion.id)
            .where(
                RuleDeletion.attempts < self._max_attempts,
                deletion_due,
            )
            .order_by(RuleDeletion.created_at)
            .limit(100)
        ).all()
        for deletion_id in deletion_ids:
            if not self.claim_deletion(deletion_id, session):
                continue
            try:
                self.sync_deletion(deletion_id, session)
                attempted += 1
            except Exception:
                logger.exception(
                    "rule deletion retry crashed deletion_id=%s",
                    deletion_id,
                )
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
