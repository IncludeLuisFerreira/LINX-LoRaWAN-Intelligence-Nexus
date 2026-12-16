import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import cast
from uuid import UUID

from linx_shared.db.base import SessionLocal
from linx_shared.models.network_connection import NetworkConnection
from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from control_api.config import settings
from control_api.models import DownlinkQueue
from control_api.providers.base import ProviderUnsupportedOperation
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
        self._now = now or (lambda: datetime.now(timezone.utc))

    def _backoff(self, attempts: int) -> timedelta:
        seconds = min(
            self._backoff_seconds * (2 ** max(attempts - 1, 0)),
            self._backoff_max_seconds,
        )
        return timedelta(seconds=seconds)

    def claim_downlink(self, downlink_id: UUID, session: Session) -> bool:
        now = self._now()
        claimed_id = session.scalar(
            update(DownlinkQueue)
            .where(
                DownlinkQueue.id == downlink_id,
                DownlinkQueue.status == "pending",
                or_(
                    DownlinkQueue.scheduled_at.is_(None),
                    DownlinkQueue.scheduled_at <= now,
                ),
            )
            .values(
                scheduled_at=now + timedelta(seconds=self._claim_ttl_seconds)
            )
            .returning(DownlinkQueue.id)
            .execution_options(synchronize_session=False)
        )
        session.commit()
        return claimed_id is not None

    def deliver(self, downlink_id: UUID, session: Session) -> DownlinkQueue:
        row = session.scalar(
            select(DownlinkQueue)
            .where(DownlinkQueue.id == downlink_id)
            .with_for_update()
        )
        if row is None:
            raise LookupError(f"downlink {downlink_id} not found")
        if row.status != "pending":
            return row
        row.attempts += 1
        connection = (
            session.get(NetworkConnection, row.network_connection_id)
            if row.network_connection_id is not None
            else None
        )
        adapter = get_adapter(
            connection, chirpstack_client=self._chirpstack_client
        )
        try:
            adapter.send_downlink(
                row.dev_eui,
                bytes(row.payload),
                row.f_port,
                row.confirmed,
                cast(NetworkConnection, connection),
            )
        except ProviderUnsupportedOperation as exc:
            row.status = "failed"
            row.last_error = str(exc)[:2000]
            session.commit()
            session.refresh(row)
            return row
        except Exception as exc:
            row.last_error = str(exc)[:2000]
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
        session.commit()
        session.refresh(row)
        logger.info(
            "downlink sent downlink_id=%s attempts=%s",
            row.id,
            row.attempts,
        )
        return row

    def retry_pending(self, session: Session) -> int:
        due_ids = session.scalars(
            select(DownlinkQueue.id)
            .where(
                DownlinkQueue.status == "pending",
                DownlinkQueue.attempts < self._max_attempts,
                DownlinkQueue.scheduled_at <= self._now(),
            )
            .order_by(DownlinkQueue.scheduled_at)
            .limit(100)
        ).all()
        attempted = 0
        for downlink_id in due_ids:
            if not self.claim_downlink(downlink_id, session):
                continue
            try:
                self.deliver(downlink_id, session)
                attempted += 1
            except Exception:
                logger.exception(
                    "downlink retry crashed downlink_id=%s", downlink_id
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
                logger.exception("downlink retry loop cycle failed")
            try:
                await asyncio.wait_for(
                    stop_event.wait(),
                    timeout=settings.downlink_worker_interval_seconds,
                )
            except TimeoutError:
                continue
