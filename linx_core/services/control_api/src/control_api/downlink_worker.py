import asyncio
import logging
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import cast
from uuid import UUID, uuid4

from linx_shared.db.base import SessionLocal
from linx_shared.models.network_connection import NetworkConnection
from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.orm import Session

from control_api.config import settings
from control_api.models import DownlinkQueue
from control_api.providers.base import (
    ProviderPermanentError,
    ProviderUnsupportedOperation,
    ProviderValidationError,
)
from control_api.providers.factory import get_adapter

logger = logging.getLogger(__name__)


class DownlinkRetryWorker:
    def __init__(
        self,
        chirpstack_client=None,
        session_factory=SessionLocal,
        max_attempts: int | None = None,
        backoff_seconds: float | None = None,
        backoff_max_seconds: float | None = None,
        claim_ttl_seconds: float | None = None,
        retention_seconds: float | None = None,
        now=None,
    ) -> None:
        self._chirpstack_client = chirpstack_client
        self._session_factory = session_factory
        self._max_attempts = (
            max_attempts
            if max_attempts is not None
            else settings.downlink_max_attempts
        )
        self._backoff_seconds = (
            backoff_seconds
            if backoff_seconds is not None
            else settings.downlink_backoff_seconds
        )
        self._backoff_max_seconds = (
            backoff_max_seconds
            if backoff_max_seconds is not None
            else settings.downlink_backoff_max_seconds
        )
        self._claim_ttl_seconds = (
            claim_ttl_seconds
            if claim_ttl_seconds is not None
            else settings.downlink_claim_ttl_seconds
        )
        self._retention_seconds = (
            retention_seconds
            if retention_seconds is not None
            else settings.downlink_retention_seconds
        )
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._claim_tokens: dict[UUID, UUID] = {}

    def _backoff(self, attempts: int) -> timedelta:
        if self._backoff_seconds >= self._backoff_max_seconds:
            return timedelta(seconds=self._backoff_max_seconds)
        exponent = min(max(attempts - 1, 0), 30)
        seconds = min(
            self._backoff_seconds * (2**exponent),
            self._backoff_max_seconds,
        )
        return timedelta(seconds=seconds)

    def claim_downlink(self, downlink_id: UUID, session: Session) -> bool:
        now = self._now()
        token = uuid4()
        claimed_id = session.scalar(
            update(DownlinkQueue)
            .where(
                DownlinkQueue.id == downlink_id,
                DownlinkQueue.status == "pending",
                DownlinkQueue.attempts < self._max_attempts,
                or_(
                    DownlinkQueue.scheduled_at.is_(None),
                    DownlinkQueue.scheduled_at <= now,
                ),
            )
            .values(
                scheduled_at=now + timedelta(seconds=self._claim_ttl_seconds),
                claim_token=token,
            )
            .returning(DownlinkQueue.id)
            .execution_options(synchronize_session=False)
        )
        session.commit()
        if claimed_id is None:
            return False
        self._claim_tokens[downlink_id] = token
        return True

    def _resolve_connection(
        self, row: DownlinkQueue, session: Session
    ) -> NetworkConnection | None:
        provider_type = (row.provider_type or "chirpstack").strip().lower()
        if row.network_connection_id is not None:
            connection = session.get(
                NetworkConnection, row.network_connection_id
            )
            if connection is None:
                raise ProviderValidationError(
                    "network connection "
                    f"{row.network_connection_id} not found"
                )
            connection_provider = (
                (connection.provider_type or "chirpstack").strip().lower()
            )
            if connection_provider != provider_type:
                raise ProviderValidationError(
                    "network connection provider "
                    f"{connection_provider} does not match queued provider "
                    f"{provider_type}"
                )
            return connection
        if provider_type != "chirpstack":
            raise ProviderValidationError(
                f"network connection missing for provider {provider_type}"
            )
        return None

    def deliver(
        self,
        downlink_id: UUID,
        session: Session,
        claim_token: UUID | None = None,
    ) -> DownlinkQueue:
        if claim_token is None:
            claim_token = self._claim_tokens.pop(downlink_id, None)
        row = session.scalar(
            select(DownlinkQueue)
            .where(DownlinkQueue.id == downlink_id)
            .with_for_update()
        )
        if row is None:
            raise LookupError(f"downlink {downlink_id} not found")
        if row.status != "pending":
            session.commit()
            return row
        if row.claim_token is not None and row.claim_token != claim_token:
            session.commit()
            logger.info(
                "downlink claim lost; skipping stale delivery "
                "downlink_id=%s",
                row.id,
            )
            return row
        if row.attempts >= self._max_attempts:
            row.status = "failed"
            row.last_error = row.last_error or "max attempts reached"
            row.claim_token = None
            session.commit()
            session.refresh(row)
            return row

        row.attempts += 1
        try:
            connection = self._resolve_connection(row, session)
            adapter = get_adapter(
                connection, chirpstack_client=self._chirpstack_client
            )
            adapter.send_downlink(
                row.dev_eui,
                bytes(row.payload),
                row.f_port,
                row.confirmed,
                cast(NetworkConnection, connection),
            )
        except (
            ProviderUnsupportedOperation,
            ProviderValidationError,
            ProviderPermanentError,
            ValueError,
        ) as exc:
            row.status = "failed"
            row.last_error = str(exc)[:2000]
            row.claim_token = None
            session.commit()
            session.refresh(row)
            logger.error(
                "downlink failed permanently downlink_id=%s attempts=%s "
                "error=%s",
                row.id,
                row.attempts,
                exc,
            )
            return row
        except Exception as exc:
            row.last_error = str(exc)[:2000]
            row.claim_token = None
            if row.attempts >= self._max_attempts:
                row.status = "failed"
                logger.error(
                    "downlink retry exhausted downlink_id=%s attempts=%s "
                    "error=%s",
                    row.id,
                    row.attempts,
                    exc,
                )
            else:
                row.status = "pending"
                row.scheduled_at = self._now() + self._backoff(row.attempts)
                logger.warning(
                    "downlink retry failed; retry scheduled downlink_id=%s "
                    "attempts=%s next=%s error=%s",
                    row.id,
                    row.attempts,
                    row.scheduled_at,
                    exc,
                )
            session.commit()
            session.refresh(row)
            return row

        row.status = "sent"
        row.sent_at = self._now()
        row.last_error = None
        row.claim_token = None
        session.commit()
        session.refresh(row)
        logger.info(
            "downlink sent downlink_id=%s attempts=%s",
            row.id,
            row.attempts,
        )
        return row

    def _cleanup_terminal(self, session: Session) -> None:
        cutoff = self._now() - timedelta(seconds=self._retention_seconds)
        session.execute(
            delete(DownlinkQueue)
            .where(
                or_(
                    and_(
                        DownlinkQueue.status == "sent",
                        func.coalesce(
                            DownlinkQueue.sent_at,
                            DownlinkQueue.created_at,
                        )
                        < cutoff,
                    ),
                    and_(
                        DownlinkQueue.status == "failed",
                        DownlinkQueue.created_at < cutoff,
                    ),
                )
            )
            .execution_options(synchronize_session=False)
        )
        session.commit()

    def _expire_exhausted(self, session: Session) -> None:
        session.execute(
            update(DownlinkQueue)
            .where(
                DownlinkQueue.status == "pending",
                DownlinkQueue.attempts >= self._max_attempts,
            )
            .values(
                status="failed",
                last_error=func.coalesce(
                    DownlinkQueue.last_error, "max attempts reached"
                ),
                claim_token=None,
            )
            .execution_options(synchronize_session=False)
        )
        session.commit()

    def retry_pending(
        self,
        session: Session,
        should_stop: Callable[[], bool] | None = None,
    ) -> int:
        if should_stop is not None and should_stop():
            return 0
        self._cleanup_terminal(session)
        self._expire_exhausted(session)
        ranked = (
            select(
                DownlinkQueue.id.label("id"),
                DownlinkQueue.scheduled_at.label("scheduled_at"),
                func.row_number()
                .over(
                    partition_by=DownlinkQueue.application_id,
                    order_by=DownlinkQueue.scheduled_at,
                )
                .label("app_rank"),
            )
            .where(
                DownlinkQueue.status == "pending",
                DownlinkQueue.attempts < self._max_attempts,
                DownlinkQueue.scheduled_at <= self._now(),
            )
            .subquery()
        )
        due_ids = session.scalars(
            select(ranked.c.id)
            .where(ranked.c.app_rank <= 10)
            .order_by(ranked.c.scheduled_at)
            .limit(100)
        ).all()
        attempted = 0
        for downlink_id in due_ids:
            if should_stop is not None and should_stop():
                break
            if not self.claim_downlink(downlink_id, session):
                continue
            token = self._claim_tokens.pop(downlink_id, None)
            try:
                row = self.deliver(downlink_id, session, claim_token=token)
                if row.claim_token is None:
                    attempted += 1
            except Exception:
                logger.exception(
                    "downlink retry crashed downlink_id=%s", downlink_id
                )
                session.rollback()
        return attempted

    def retry_once(self, should_stop: Callable[[], bool] | None = None) -> int:
        with self._session_factory() as session:
            return self.retry_pending(session, should_stop=should_stop)

    async def run_forever(self, stop_event: asyncio.Event) -> None:
        while not stop_event.is_set():
            try:
                await asyncio.to_thread(self.retry_once, stop_event.is_set)
            except Exception:
                logger.exception("downlink retry loop cycle failed")
            try:
                await asyncio.wait_for(
                    stop_event.wait(),
                    timeout=settings.downlink_worker_interval_seconds,
                )
            except TimeoutError:
                continue
