"""Observabilidade operacional LINX (CloudWatch EMF + SLO)."""

from linx_shared.observability.emf import (
    ALLOWED_DIMENSIONS,
    ALLOWED_UNITS,
    DIMENSION_APP,
    DIMENSION_SERVICE,
    DIMENSION_TENANT,
    FORBIDDEN_DIMENSIONS,
    NAMESPACE,
    EmfEmitter,
    InvalidMetricError,
    MetricSample,
    build_emf_record,
    emit_metric,
    validate_dimension_names,
)
from linx_shared.observability.metrics import (
    METRIC_CATALOG,
    MetricSpec,
    metric_spec,
)

__all__ = [
    "ALLOWED_DIMENSIONS",
    "ALLOWED_UNITS",
    "DIMENSION_APP",
    "DIMENSION_SERVICE",
    "DIMENSION_TENANT",
    "FORBIDDEN_DIMENSIONS",
    "NAMESPACE",
    "EmfEmitter",
    "InvalidMetricError",
    "MetricSample",
    "build_emf_record",
    "emit_metric",
    "validate_dimension_names",
    "METRIC_CATALOG",
    "MetricSpec",
    "metric_spec",
]
