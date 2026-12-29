"""Metering agregado por tenant/app (#457).

Regras:
- contadores em ``usage_daily`` usam ``INSERT ... ON CONFLICT + delta``;
- o delta só é aplicado depois de um claim único em ``usage_event`` por
  ``(event_id, metric)`` — retries/reprocessamentos não duplicam uso;
- ``storage_bytes`` é gauge diário (dia UTC, snapshot 00:00 UTC) e usa
  ``SET`` com valor absoluto, nunca delta;
- escritas são best-effort em sessão própria e nunca retêm/derrubam a
  transação crítica da operação medida; falha gera log ``usage.write_failed``
  e métrica EMF ``UsageWriteFailed``;
- o uso é aproximado/melhor esforço (não é fonte transacional exata).
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

from linx_shared.db.base import SessionLocal
from linx_shared.models.usage import (
    USAGE_API_REQUESTS,
    USAGE_BYTES_DOWNLINK,
    USAGE_BYTES_UPLINK,
    USAGE_DEVICES,
    USAGE_DOWNLINKS,
    USAGE_GAUGE_METRICS,
    USAGE_METRICS,
    USAGE_STORAGE_BYTES,
    USAGE_UPLINKS,
    USAGE_WEBHOOK_DELIVERIES,
    UsageDaily,
    UsageEvent,
)
from linx_shared.observability.emf import EmfEmitter
from linx_shared.observability.metrics import (
    METRIC_USAGE_API_REQUESTS,
    METRIC_USAGE_BYTES_DOWNLINK,
    METRIC_USAGE_BYTES_UPLINK,
    METRIC_USAGE_DEVICES,
    METRIC_USAGE_DOWNLINKS,
    METRIC_USAGE_STORAGE_BYTES,
    METRIC_USAGE_UPLINKS,
    METRIC_USAGE_WEBHOOK_DELIVERIES,
    METRIC_USAGE_WRITE_FAILED,
    SERVICE_CONTROL_API,
)
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

USAGE_EMF_METRICS: dict[str, tuple[str, str]] = {
    USAGE_DEVICES: (METRIC_USAGE_DEVICES, "Count"),
    USAGE_UPLINKS: (METRIC_USAGE_UPLINKS, "Count"),
    USAGE_DOWNLINKS: (METRIC_USAGE_DOWNLINKS, "Count"),
    USAGE_BYTES_UPLINK: (METRIC_USAGE_BYTES_UPLINK, "Bytes"),
    USAGE_BYTES_DOWNLINK: (METRIC_USAGE_BYTES_DOWNLINK, "Bytes"),
    USAGE_STORAGE_BYTES: (METRIC_USAGE_STORAGE_BYTES, "Bytes"),
    USAGE_API_REQUESTS: (METRIC_USAGE_API_REQUESTS, "Count"),
    USAGE_WEBHOOK_DELIVERIES: (
        METRIC_USAGE_WEBHOOK_DELIVERIES,
        "Count",
    ),
}

_session_factory: Callable[[], Session] = SessionLocal
_emitter = EmfEmitter(SERVICE_CONTROL_API)


def utc_day(now: datetime | None = None) -> date:
    """Dia UTC canônico para buckets de uso."""
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return current.astimezone(timezone.utc).date()


def emf_metric_for(metric: str) -> tuple[str, str]:
    try:
        return USAGE_EMF_METRICS[metric]
    except KeyError as exc:
        raise ValueError(f"unsupported usage metric: {metric}") from exc


def _emit_usage(
    metric: str,
    value: int,
    *,
    tenant_id: uuid.UUID,
    app_id: uuid.UUID | None,
) -> None:
    name, unit = emf_metric_for(metric)
    try:
        _emitter.emit_metric(
            name,
            value,
            unit,
            tenant_id=str(tenant_id),
            app_id=str(app_id) if app_id is not None else None,
        )
    except Exception:  # noqa: BLE001 - EMF nunca derruba o metering
        logger.warning("usage.emf_failed metric=%s", metric, exc_info=True)


def _emit_write_failed(
    metric: str,
    *,
    tenant_id: uuid.UUID,
    app_id: uuid.UUID | None,
) -> None:
    try:
        _emitter.emit_metric(
            METRIC_USAGE_WRITE_FAILED,
            1,
            "Count",
            tenant_id=str(tenant_id),
            app_id=str(app_id) if app_id is not None else None,
        )
    except Exception:  # noqa: BLE001
        pass


def _log_write_failed(
    metric: str,
    tenant_id: uuid.UUID,
    app_id: uuid.UUID | None,
    event_id: str | None,
    exc: Exception,
) -> None:
    logger.error(
        "usage.write_failed metric=%s tenant_id=%s app_id=%s event_id=%s "
        "error=%s",
        metric,
        tenant_id,
        app_id,
        event_id,
        type(exc).__name__,
        extra={
            "event": "usage.write_failed",
            "usage_metric": metric,
            "tenant_id": str(tenant_id),
        },
        exc_info=exc,
    )
    _emit_write_failed(metric, tenant_id=tenant_id, app_id=app_id)


def record_usage(
    *,
    tenant_id: uuid.UUID,
    app_id: uuid.UUID,
    metric: str,
    delta: int,
    event_id: str,
    day: date | None = None,
    now: datetime | None = None,
    session_factory: Callable[[], Session] | None = None,
) -> bool:
    """Registra ``delta`` de contador; devolve ``True`` se aplicou o delta.

    A operação é idempotente por ``(event_id, metric)``. Qualquer falha é
    absorvida (best-effort), logada e sinalizada via ``UsageWriteFailed``.
    """
    if metric not in USAGE_METRICS:
        raise ValueError(f"unsupported usage metric: {metric}")
    if metric in USAGE_GAUGE_METRICS:
        raise ValueError(
            f"gauge metric must use record_storage_gauge: {metric}"
        )
    if isinstance(delta, bool) or not isinstance(delta, int) or delta <= 0:
        raise ValueError("delta must be a positive integer")
    if not isinstance(event_id, str) or not event_id.strip():
        raise ValueError("event_id is required")
    tenant_uuid = uuid.UUID(str(tenant_id))
    app_uuid = uuid.UUID(str(app_id))
    current = now or datetime.now(timezone.utc)
    bucket_day = day or utc_day(current)
    factory = session_factory or _session_factory
    session: Session | None = None
    try:
        session = factory()
        claim = session.execute(
            pg_insert(UsageEvent)
            .values(
                event_id=event_id.strip(),
                metric=metric,
                tenant_id=tenant_uuid,
                app_id=app_uuid,
                created_at=current,
            )
            .on_conflict_do_nothing(index_elements=["event_id", "metric"])
            .returning(UsageEvent.event_id)
        ).scalar_one_or_none()
        if claim is None:
            session.commit()
            return False
        upsert = pg_insert(UsageDaily).values(
            tenant_id=tenant_uuid,
            app_id=app_uuid,
            metric=metric,
            day=bucket_day,
            value=delta,
            updated_at=current,
        )
        upsert = upsert.on_conflict_do_update(
            index_elements=["tenant_id", "app_id", "metric", "day"],
            set_={
                "value": UsageDaily.value + delta,
                "updated_at": current,
            },
        )
        session.execute(upsert)
        session.commit()
    except Exception as exc:  # noqa: BLE001 - metering best-effort
        if session is not None:
            try:
                session.rollback()
            except Exception:  # noqa: BLE001
                pass
        _log_write_failed(metric, tenant_uuid, app_uuid, event_id, exc)
        return False
    finally:
        if session is not None:
            try:
                session.close()
            except Exception:  # noqa: BLE001
                pass
    _emit_usage(metric, delta, tenant_id=tenant_uuid, app_id=app_uuid)
    return True


def record_storage_gauge(
    *,
    tenant_id: uuid.UUID,
    app_id: uuid.UUID,
    value: int,
    day: date | None = None,
    now: datetime | None = None,
    session_factory: Callable[[], Session] | None = None,
) -> bool:
    """Atualiza o gauge diário ``storage_bytes`` com valor absoluto (SET)."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("storage gauge value must be a non-negative integer")
    tenant_uuid = uuid.UUID(str(tenant_id))
    app_uuid = uuid.UUID(str(app_id))
    current = now or datetime.now(timezone.utc)
    bucket_day = day or utc_day(current)
    factory = session_factory or _session_factory
    session: Session | None = None
    try:
        session = factory()
        upsert = pg_insert(UsageDaily).values(
            tenant_id=tenant_uuid,
            app_id=app_uuid,
            metric=USAGE_STORAGE_BYTES,
            day=bucket_day,
            value=value,
            updated_at=current,
        )
        upsert = upsert.on_conflict_do_update(
            index_elements=["tenant_id", "app_id", "metric", "day"],
            set_={"value": value, "updated_at": current},
        )
        session.execute(upsert)
        session.commit()
    except Exception as exc:  # noqa: BLE001 - metering best-effort
        if session is not None:
            try:
                session.rollback()
            except Exception:  # noqa: BLE001
                pass
        _log_write_failed(
            USAGE_STORAGE_BYTES,
            tenant_uuid,
            app_uuid,
            f"storage:{app_uuid}:{bucket_day}",
            exc,
        )
        return False
    finally:
        if session is not None:
            try:
                session.close()
            except Exception:  # noqa: BLE001
                pass
    _emit_usage(
        USAGE_STORAGE_BYTES, value, tenant_id=tenant_uuid, app_id=app_uuid
    )
    return True


def claim_event_id(
    event_id: str,
    *,
    tenant_id: uuid.UUID,
    app_id: uuid.UUID | None = None,
    metric: str = "claim",
    session_factory: Callable[[], Session] | None = None,
) -> bool:
    """Claim genérico best-effort (usado para deduplicar avisos/auditoria)."""
    if not isinstance(event_id, str) or not event_id.strip():
        return False
    tenant_uuid = uuid.UUID(str(tenant_id))
    app_uuid = uuid.UUID(str(app_id)) if app_id is not None else None
    factory = session_factory or _session_factory
    session: Session | None = None
    try:
        session = factory()
        inserted = session.execute(
            pg_insert(UsageEvent)
            .values(
                event_id=event_id.strip(),
                metric=metric,
                tenant_id=tenant_uuid,
                app_id=app_uuid,
                created_at=datetime.now(timezone.utc),
            )
            .on_conflict_do_nothing(index_elements=["event_id", "metric"])
            .returning(UsageEvent.event_id)
        ).scalar_one_or_none()
        session.commit()
        return inserted is not None
    except Exception:  # noqa: BLE001
        if session is not None:
            try:
                session.rollback()
            except Exception:  # noqa: BLE001
                pass
        logger.warning(
            "usage.claim_failed event_id=%s tenant_id=%s",
            event_id,
            tenant_uuid,
            exc_info=True,
        )
        return False
    finally:
        if session is not None:
            try:
                session.close()
            except Exception:  # noqa: BLE001
                pass


def seconds_until_utc_midnight(now: datetime | None = None) -> float:
    """Segundos até o próximo 00:00 UTC (agendamento do gauge diário)."""
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    current = current.astimezone(timezone.utc)
    next_midnight = datetime.combine(
        current.date() + timedelta(days=1), time.min, tzinfo=timezone.utc
    )
    return max(0.0, (next_midnight - current).total_seconds())


class StorageGaugeCollector:
    """Snapshot diário de storage (00:00 UTC) com valor absoluto."""

    def __init__(
        self,
        source: Callable[[], Iterable[tuple[uuid.UUID, uuid.UUID, int]]],
        *,
        now_factory: Callable[[], datetime] | None = None,
        sleep: Callable[[float], Any] = asyncio.sleep,
    ) -> None:
        self._source = source
        self._now = now_factory or (lambda: datetime.now(timezone.utc))
        self._sleep = sleep

    def snapshot_once(self, now: datetime | None = None) -> int:
        reference = now or self._now()
        bucket_day = utc_day(reference)
        written = 0
        for tenant_id, app_id, value in self._source():
            if record_storage_gauge(
                tenant_id=tenant_id,
                app_id=app_id,
                value=int(value),
                day=bucket_day,
                now=reference,
            ):
                written += 1
        return written

    async def run_forever(self, stop_event: asyncio.Event | None = None):
        stop = stop_event or asyncio.Event()
        while not stop.is_set():
            delay = seconds_until_utc_midnight(self._now())
            try:
                await asyncio.wait_for(stop.wait(), timeout=delay)
                break
            except TimeoutError:
                pass
            self.snapshot_once(now=self._now())


@dataclass(frozen=True)
class UsageRowView:
    tenant_id: uuid.UUID
    app_id: uuid.UUID
    metric: str
    day: date
    value: int


def list_usage_rows(
    db: Session,
    *,
    tenant_id: uuid.UUID,
    day_from: date,
    day_to: date,
    app_id: uuid.UUID | None = None,
    metric: str | None = None,
) -> list[UsageRowView]:
    query = select(UsageDaily).where(
        UsageDaily.tenant_id == tenant_id,
        UsageDaily.day >= day_from,
        UsageDaily.day <= day_to,
    )
    if app_id is not None:
        query = query.where(UsageDaily.app_id == app_id)
    if metric is not None:
        query = query.where(UsageDaily.metric == metric)
    rows = db.scalars(
        query.order_by(
            UsageDaily.day,
            UsageDaily.app_id,
            UsageDaily.metric,
        )
    ).all()
    return [
        UsageRowView(
            tenant_id=row.tenant_id,
            app_id=row.app_id,
            metric=row.metric,
            day=row.day,
            value=int(row.value),
        )
        for row in rows
    ]


def summarize_usage(
    db: Session,
    *,
    tenant_id: uuid.UUID,
    day_from: date,
    day_to: date,
    app_id: uuid.UUID | None = None,
    metric: str | None = None,
) -> tuple[dict[str, int], dict[uuid.UUID, dict[str, int]]]:
    """Totais por métrica e por app; gauge usa máximo (snapshot)."""
    rows = list_usage_rows(
        db,
        tenant_id=tenant_id,
        day_from=day_from,
        day_to=day_to,
        app_id=app_id,
        metric=metric,
    )
    totals: dict[str, int] = {}
    by_app: dict[uuid.UUID, dict[str, int]] = {}
    for row in rows:
        app_totals = by_app.setdefault(row.app_id, {})
        if row.metric in USAGE_GAUGE_METRICS:
            totals[row.metric] = max(totals.get(row.metric, 0), row.value)
            app_totals[row.metric] = max(
                app_totals.get(row.metric, 0), row.value
            )
        else:
            totals[row.metric] = totals.get(row.metric, 0) + row.value
            app_totals[row.metric] = app_totals.get(row.metric, 0) + row.value
    return totals, by_app


def sum_metric_for_day(
    db: Session,
    *,
    tenant_id: uuid.UUID,
    metric: str,
    day: date,
) -> int:
    value = db.scalar(
        select(func.coalesce(func.sum(UsageDaily.value), 0)).where(
            UsageDaily.tenant_id == tenant_id,
            UsageDaily.metric == metric,
            UsageDaily.day == day,
        )
    )
    return int(value or 0)


def latest_storage_gauge(
    db: Session, *, tenant_id: uuid.UUID, as_of: date
) -> int:
    latest_day = db.scalar(
        select(func.max(UsageDaily.day)).where(
            UsageDaily.tenant_id == tenant_id,
            UsageDaily.metric == USAGE_STORAGE_BYTES,
            UsageDaily.day <= as_of,
        )
    )
    if latest_day is None:
        return 0
    rows = db.scalars(
        select(UsageDaily).where(
            UsageDaily.tenant_id == tenant_id,
            UsageDaily.metric == USAGE_STORAGE_BYTES,
            UsageDaily.day == latest_day,
        )
    ).all()
    return int(sum(int(row.value) for row in rows))
