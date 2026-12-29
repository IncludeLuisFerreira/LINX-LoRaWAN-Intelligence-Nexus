"""Visão operacional read-only de métricas e SLOs por tenant (#455).

Somente operação: alarmes + visão filtrável read-only. Notificação ao cliente
e UI de frontend ficam fora desta issue.

Isolamento:
- ``TenantId`` vem exclusivamente do path autenticado e é validado por
  ``ensure_tenant_access`` antes de qualquer chamada ao CloudWatch/RabbitMQ;
- ``AppId`` vem das aplicações do tenant no banco (nunca de query/body);
- parâmetros de identidade/dimensão na query (``tenant_id``, ``app_id``,
  ``dimensions`` etc.) são rejeitados com 422;
- a resposta não devolve dimensões brutas nem séries de outros tenants.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from linx_shared.core.exceptions import ExternalServiceError
from linx_shared.db.base import get_db
from linx_shared.models.application import Application
from linx_shared.models.tenant import Tenant
from linx_shared.observability.metrics import (
    METRIC_CATALOG,
    METRIC_EDGE_CONSUMED,
    METRIC_EDGE_CROSS_TENANT_DROPPED,
    METRIC_EDGE_REJECTED,
    METRIC_INGEST_DEAD_LETTERED,
    METRIC_INGEST_FAILED,
    METRIC_INGEST_LATENCY,
    METRIC_INGEST_PROCESSED,
    METRIC_QUEUE_LAG,
    METRIC_ROUTING_FAILED,
    METRIC_ROUTING_PUBLISHED,
    METRIC_ROUTING_REJECTED,
    METRIC_STREAM_GAPS,
    METRIC_WEBHOOK_DEAD_LETTERED,
    METRIC_WEBHOOK_DELIVERED,
    METRIC_WEBHOOK_FAILED,
    SERVICE_CONTROL_API,
    SERVICE_ROUTING,
    SERVICE_TELEMETRY_CONSUMER,
    SERVICE_TELEMETRY_EDGE,
)
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session

from control_api.auth import get_current_principal
from control_api.authorization import ensure_tenant_access
from control_api.dependencies import get_cloudwatch_reader, get_rabbitmq_client
from control_api.observability.cloudwatch import (
    MetricQuery,
    MetricResult,
    MetricsReader,
)
from control_api.observability.queues import (
    emit_queue_metrics,
    map_tenant_queues,
)
from control_api.rabbitmq_client import RabbitMQClient

router = APIRouter(prefix="/api/v1/tenant", tags=["Observability"])

_SERVICE_ALB = "application-elb"
_ALB_METRIC_EXPRESSIONS = {
    "HTTPCode_Target_5XX_Count": (
        r"""SEARCH('{AWS/ApplicationELB,LoadBalancer} """
        r"""MetricName="HTTPCode_Target_5XX_Count"', 'Sum', {period})"""
    ),
    "RequestCount": (
        r"""SEARCH('{AWS/ApplicationELB,LoadBalancer} """
        r"""MetricName="RequestCount"', 'Sum', {period})"""
    ),
}

MAX_WINDOW_MINUTES = 1440
_MIN_WINDOW_MINUTES = 5
_MIN_PERIOD_SECONDS = 60
_MAX_PERIOD_SECONDS = 3600
_FORBIDDEN_QUERY_KEYS = frozenset(
    {
        "tenant",
        "tenant_id",
        "tenantid",
        "app",
        "app_id",
        "appid",
        "dimension",
        "dimensions",
        "dimension_names",
        "service_dimension",
    }
)


class SloView(BaseModel):
    name: str
    description: str
    target: float
    comparator: Literal["gte", "lte"]
    unit: str
    value: float | None
    status: Literal["ok", "breach", "no_data"]


class SloResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tenant_id: uuid.UUID
    window_minutes: int
    period_seconds: int
    generated_at: datetime
    slos: list[SloView]


class MetricPointView(BaseModel):
    timestamp: datetime
    value: float


class MetricSeriesResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tenant_id: uuid.UUID
    metric: str
    service: str
    stat: str
    unit: str
    window_minutes: int
    period_seconds: int
    points: list[MetricPointView]


class QueueMetricView(BaseModel):
    app_id: str
    name: str
    kind: Literal["main", "canonical", "edge", "dlq"]
    depth: int
    ready: int
    unacknowledged: int
    lag: int


class QueuesResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tenant_id: uuid.UUID
    total_depth: int
    total_lag: int
    queues: list[QueueMetricView]


@dataclass(frozen=True)
class SloSpec:
    name: str
    description: str
    service: str
    target: float
    comparator: Literal["gte", "lte"]
    unit: str
    kind: Literal["ratio", "avg", "sum", "max"]
    numerator: tuple[str, ...] = ()
    denominator: tuple[str, ...] = ()
    metrics: tuple[str, ...] = ()


SLO_SPECS: tuple[SloSpec, ...] = (
    SloSpec(
        name="ingest_success_rate",
        description="Taxa de ingestão processada sem falha definitiva.",
        service=SERVICE_TELEMETRY_CONSUMER,
        target=0.99,
        comparator="gte",
        unit="ratio",
        kind="ratio",
        numerator=(METRIC_INGEST_PROCESSED,),
        denominator=(METRIC_INGEST_PROCESSED, METRIC_INGEST_FAILED),
    ),
    SloSpec(
        name="ingest_latency_avg_ms",
        description="Latência média de processamento da ingestão.",
        service=SERVICE_TELEMETRY_CONSUMER,
        target=500.0,
        comparator="lte",
        unit="Milliseconds",
        kind="avg",
        metrics=(METRIC_INGEST_LATENCY,),
    ),
    SloSpec(
        name="ingest_dlq_free",
        description="Nenhuma mensagem de telemetria enviada para DLQ.",
        service=SERVICE_TELEMETRY_CONSUMER,
        target=0.0,
        comparator="lte",
        unit="Count",
        kind="sum",
        metrics=(METRIC_INGEST_DEAD_LETTERED,),
    ),
    SloSpec(
        name="routing_success_rate",
        description="Taxa de publicação confirmada no RabbitMQ.",
        service=SERVICE_ROUTING,
        target=0.99,
        comparator="gte",
        unit="ratio",
        kind="ratio",
        numerator=(METRIC_ROUTING_PUBLISHED,),
        denominator=(
            METRIC_ROUTING_PUBLISHED,
            METRIC_ROUTING_FAILED,
            METRIC_ROUTING_REJECTED,
        ),
    ),
    SloSpec(
        name="edge_success_rate",
        description="Taxa de eventos aceites/consumidos no edge do tenant.",
        service=SERVICE_TELEMETRY_EDGE,
        target=0.99,
        comparator="gte",
        unit="ratio",
        kind="ratio",
        numerator=(METRIC_EDGE_CONSUMED,),
        denominator=(
            METRIC_EDGE_CONSUMED,
            METRIC_EDGE_REJECTED,
            METRIC_EDGE_CROSS_TENANT_DROPPED,
        ),
    ),
    SloSpec(
        name="webhook_success_rate",
        description="Taxa de entregas de webhook concluídas com sucesso.",
        service=SERVICE_TELEMETRY_EDGE,
        target=0.95,
        comparator="gte",
        unit="ratio",
        kind="ratio",
        numerator=(METRIC_WEBHOOK_DELIVERED,),
        denominator=(
            METRIC_WEBHOOK_DELIVERED,
            METRIC_WEBHOOK_FAILED,
            METRIC_WEBHOOK_DEAD_LETTERED,
        ),
    ),
    SloSpec(
        name="webhook_dlq_free",
        description="Nenhuma entrega de webhook encerrada como dead/DLQ.",
        service=SERVICE_TELEMETRY_EDGE,
        target=0.0,
        comparator="lte",
        unit="Count",
        kind="sum",
        metrics=(METRIC_WEBHOOK_DEAD_LETTERED,),
    ),
    SloSpec(
        name="stream_gap_free",
        description="Nenhum frame de gap emitido em streams SSE.",
        service=SERVICE_TELEMETRY_EDGE,
        target=0.0,
        comparator="lte",
        unit="Count",
        kind="sum",
        metrics=(METRIC_STREAM_GAPS,),
    ),
    SloSpec(
        name="queue_lag_max",
        description=(
            "Lag máximo (mensagens ready) nas filas RabbitMQ do tenant."
        ),
        service=SERVICE_CONTROL_API,
        target=1000.0,
        comparator="lte",
        unit="Count",
        kind="max",
        metrics=(METRIC_QUEUE_LAG,),
    ),
    SloSpec(
        name="http_5xx_rate",
        description=(
            "Taxa de respostas 5XX no ALB (métrica global de infraestrutura)."
        ),
        service=_SERVICE_ALB,
        target=0.01,
        comparator="lte",
        unit="ratio",
        kind="ratio",
        numerator=("HTTPCode_Target_5XX_Count",),
        denominator=("HTTPCode_Target_5XX_Count", "RequestCount"),
    ),
)

_ALLOWED_SERVICES = frozenset(
    {service for spec in METRIC_CATALOG.values() for service in spec.services}
    | {spec.service for spec in SLO_SPECS}
)


def _reject_identity_query(request: Request) -> None:
    keys = {key.lower() for key in request.query_params.keys()}
    forbidden = sorted(keys & _FORBIDDEN_QUERY_KEYS)
    if forbidden:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                "TenantId/AppId/dimensões vêm do contexto autenticado e do "
                "banco; remova da query: " + ", ".join(forbidden)
            ),
        )


def _authorize_tenant(
    db: Session,
    principal: dict[str, Any] | None,
    tenant_id: uuid.UUID,
) -> None:
    tenant = db.get(Tenant, tenant_id)
    if tenant is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tenant not found!",
        )
    # Negado antes de qualquer chamada ao CloudWatch/RabbitMQ.
    ensure_tenant_access(principal, tenant_id)


def _tenant_app_ids(db: Session, tenant_id: uuid.UUID) -> list[uuid.UUID]:
    rows = db.scalars(
        select(Application.id)
        .where(Application.tenant_id == tenant_id)
        .order_by(Application.id)
    ).all()
    return [row for row in rows if isinstance(row, uuid.UUID)]


def _validate_window(
    window_minutes: int, period_seconds: int
) -> tuple[datetime, datetime]:
    if not _MIN_WINDOW_MINUTES <= window_minutes <= MAX_WINDOW_MINUTES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                f"window_minutes deve estar entre {_MIN_WINDOW_MINUTES} e "
                f"{MAX_WINDOW_MINUTES}"
            ),
        )
    if not _MIN_PERIOD_SECONDS <= period_seconds <= _MAX_PERIOD_SECONDS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                f"period_seconds deve estar entre {_MIN_PERIOD_SECONDS} e "
                f"{_MAX_PERIOD_SECONDS}"
            ),
        )
    end = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    start = end - timedelta(minutes=window_minutes)
    return start, end


def _stat_for(metric_name: str) -> tuple[str, str]:
    spec = METRIC_CATALOG[metric_name]
    stat = "Average" if spec.aggregation == "Average" else "Sum"
    return stat, spec.unit


def _query_metrics(
    reader: MetricsReader,
    *,
    metrics: set[str],
    service: str,
    app_ids: list[uuid.UUID],
    period_seconds: int,
    start: datetime,
    end: datetime,
    id_prefix: str = "q",
) -> tuple[dict[str, MetricResult], dict[str, list[str]]]:
    queries: list[MetricQuery] = []
    ids_by_key: dict[tuple[str, str], list[str]] = {}
    for metric_name in sorted(metrics):
        stat, _unit = _stat_for(metric_name)
        for app_id in app_ids:
            query_id = f"{id_prefix}{len(queries)}"
            queries.append(
                MetricQuery(
                    id=query_id,
                    metric_name=metric_name,
                    service=service,
                    app_id=str(app_id),
                    stat=stat,
                    period=period_seconds,
                )
            )
            ids_by_key.setdefault((metric_name, stat), []).append(query_id)
    if not queries:
        return {}, {}
    try:
        results = reader.get_metric_data(queries, start=start, end=end)
    except ExternalServiceError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Observability backend unavailable",
        ) from exc
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Observability backend unavailable",
        ) from exc
    grouped: dict[str, list[str]] = {}
    for (metric_name, _stat), ids in ids_by_key.items():
        grouped.setdefault(metric_name, []).extend(ids)
    return results, grouped


def _values_for(
    results: dict[str, MetricResult], ids_by_metric: dict[str, list[str]]
) -> dict[str, list[float]]:
    values: dict[str, list[float]] = {}
    for metric_name, query_ids in ids_by_metric.items():
        found: list[float] = []
        for query_id in query_ids:
            result = results.get(query_id)
            if result is None:
                continue
            found.extend(point.value for point in result.points)
        if found:
            values[metric_name] = found
    return values


def _compute_slo(spec: SloSpec, values: dict[str, list[float]]) -> SloView:
    value: float | None = None
    if spec.kind == "ratio":
        numerator = sum(
            sum(values.get(metric, [])) for metric in spec.numerator
        )
        denominator = sum(
            sum(values.get(metric, [])) for metric in spec.denominator
        )
        if denominator > 0:
            value = numerator / denominator
    elif spec.kind == "avg":
        samples = [
            item for metric in spec.metrics for item in values.get(metric, [])
        ]
        if samples:
            value = sum(samples) / len(samples)
    elif spec.kind == "max":
        samples = [
            item for metric in spec.metrics for item in values.get(metric, [])
        ]
        if samples:
            value = max(samples)
    else:
        if any(metric in values for metric in spec.metrics):
            value = sum(sum(values.get(metric, [])) for metric in spec.metrics)
    if value is None:
        return SloView(
            name=spec.name,
            description=spec.description,
            target=spec.target,
            comparator=spec.comparator,
            unit=spec.unit,
            value=None,
            status="no_data",
        )
    if spec.comparator == "gte":
        ok = value >= spec.target
    else:
        ok = value <= spec.target
    return SloView(
        name=spec.name,
        description=spec.description,
        target=spec.target,
        comparator=spec.comparator,
        unit=spec.unit,
        value=round(value, 6),
        status="ok" if ok else "breach",
    )


@router.get(
    "/{tenant_id}/observability/slo",
    response_model=SloResponse,
)
def get_tenant_slo(
    tenant_id: uuid.UUID,
    request: Request,
    window_minutes: int = Query(default=60, ge=1, le=MAX_WINDOW_MINUTES),
    period_seconds: int = Query(default=300, ge=1, le=3600),
    service: str | None = Query(default=None),
    db: Session = Depends(get_db),
    principal: dict[str, Any] | None = Depends(get_current_principal),
    reader: MetricsReader = Depends(get_cloudwatch_reader),
) -> SloResponse:
    _authorize_tenant(db, principal, tenant_id)
    _reject_identity_query(request)
    if service is not None and service not in _ALLOWED_SERVICES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Unknown observability service",
        )
    start, end = _validate_window(window_minutes, period_seconds)
    specs = [
        spec
        for spec in SLO_SPECS
        if service is None or spec.service == service
    ]
    app_ids = _tenant_app_ids(db, tenant_id)
    by_service: dict[str, set[str]] = {}
    for spec in specs:
        by_service.setdefault(spec.service, set()).update(
            metric
            for metric in (*spec.numerator, *spec.denominator, *spec.metrics)
        )
    results: dict[str, MetricResult] = {}
    ids_by_service_metric: dict[tuple[str, str], list[str]] = {}
    alb_metrics = by_service.pop(_SERVICE_ALB, set())
    if alb_metrics:
        alb_queries = [
            MetricQuery(
                id=f"alb{index}",
                metric_name=metric_name,
                expression=_ALB_METRIC_EXPRESSIONS[metric_name].replace(
                    "{period}", str(period_seconds)
                ),
                period=period_seconds,
            )
            for index, metric_name in enumerate(sorted(alb_metrics))
        ]
        try:
            alb_results = reader.get_metric_data(
                alb_queries, start=start, end=end
            )
        except ExternalServiceError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Observability backend unavailable",
            ) from exc
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Observability backend unavailable",
            ) from exc
        results.update(alb_results)
        for query in alb_queries:
            ids_by_service_metric.setdefault(
                (_SERVICE_ALB, query.metric_name), []
            ).append(query.id)
    for service_index, (slo_service, slo_metrics) in enumerate(
        sorted(by_service.items())
    ):
        service_results, grouped = _query_metrics(
            reader,
            metrics=slo_metrics,
            service=slo_service,
            app_ids=app_ids,
            period_seconds=period_seconds,
            start=start,
            end=end,
            id_prefix=f"s{service_index}_",
        )
        results.update(service_results)
        for metric_name, ids in grouped.items():
            ids_by_service_metric.setdefault(
                (slo_service, metric_name), []
            ).extend(ids)
    slo_views: list[SloView] = []
    for spec in specs:
        ids_by_metric = {
            metric: ids_by_service_metric.get((spec.service, metric), [])
            for metric in (
                *spec.numerator,
                *spec.denominator,
                *spec.metrics,
            )
        }
        values = _values_for(results, ids_by_metric)
        slo_views.append(_compute_slo(spec, values))
    return SloResponse(
        tenant_id=tenant_id,
        window_minutes=window_minutes,
        period_seconds=period_seconds,
        generated_at=datetime.now(timezone.utc),
        slos=slo_views,
    )


@router.get(
    "/{tenant_id}/observability/metrics",
    response_model=MetricSeriesResponse,
)
def get_tenant_metric(
    tenant_id: uuid.UUID,
    request: Request,
    metric: str = Query(default=METRIC_INGEST_PROCESSED),
    window_minutes: int = Query(default=60, ge=1, le=MAX_WINDOW_MINUTES),
    period_seconds: int = Query(default=300, ge=1, le=3600),
    service: str | None = Query(default=None),
    db: Session = Depends(get_db),
    principal: dict[str, Any] | None = Depends(get_current_principal),
    reader: MetricsReader = Depends(get_cloudwatch_reader),
) -> MetricSeriesResponse:
    _authorize_tenant(db, principal, tenant_id)
    _reject_identity_query(request)
    spec = METRIC_CATALOG.get(metric)
    if spec is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Unknown observability metric",
        )
    if service is None:
        service = spec.services[0]
    if service not in spec.services:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Metric is not emitted by this service",
        )
    start, end = _validate_window(window_minutes, period_seconds)
    app_ids = _tenant_app_ids(db, tenant_id)
    results, ids_by_metric = _query_metrics(
        reader,
        metrics={metric},
        service=service,
        app_ids=app_ids,
        period_seconds=period_seconds,
        start=start,
        end=end,
    )
    stat = _stat_for(metric)[0]
    points_by_ts: dict[datetime, list[float]] = {}
    for query_id in ids_by_metric.get(metric, []):
        result = results.get(query_id)
        if result is None:
            continue
        for point in result.points:
            points_by_ts.setdefault(point.timestamp, []).append(point.value)
    points: list[MetricPointView] = []
    for timestamp in sorted(points_by_ts):
        samples = points_by_ts[timestamp]
        if stat == "Average":
            value = sum(samples) / len(samples)
        else:
            value = sum(samples)
        points.append(MetricPointView(timestamp=timestamp, value=value))
    return MetricSeriesResponse(
        tenant_id=tenant_id,
        metric=metric,
        service=service,
        stat=stat,
        unit=spec.unit,
        window_minutes=window_minutes,
        period_seconds=period_seconds,
        points=points,
    )


@router.get(
    "/{tenant_id}/observability/queues",
    response_model=QueuesResponse,
)
def get_tenant_queues(
    tenant_id: uuid.UUID,
    request: Request,
    db: Session = Depends(get_db),
    principal: dict[str, Any] | None = Depends(get_current_principal),
    rabbitmq: RabbitMQClient = Depends(get_rabbitmq_client),
) -> QueuesResponse:
    _authorize_tenant(db, principal, tenant_id)
    _reject_identity_query(request)
    app_ids = _tenant_app_ids(db, tenant_id)
    if not app_ids:
        return QueuesResponse(
            tenant_id=tenant_id, total_depth=0, total_lag=0, queues=[]
        )
    try:
        rows = rabbitmq.list_queues()
    except ExternalServiceError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="RabbitMQ management unavailable",
        ) from exc
    queues = map_tenant_queues(rows, app_ids)
    emit_queue_metrics(tenant_id=tenant_id, queues=queues)
    return QueuesResponse(
        tenant_id=tenant_id,
        total_depth=sum(item.depth for item in queues),
        total_lag=sum(item.lag for item in queues),
        queues=[
            QueueMetricView(
                app_id=item.app_id,
                name=item.name,
                kind=item.kind,  # type: ignore[arg-type]
                depth=item.depth,
                ready=item.ready,
                unacknowledged=item.unacknowledged,
                lag=item.lag,
            )
            for item in queues
        ],
    )
