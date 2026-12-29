"""Emissor CloudWatch Embedded Metric Format (EMF) com dimensões fixas.

Regras de contrato (issue #455):

* as únicas dimensões aceitas são ``Service``, ``TenantId`` e ``AppId``;
* dimensões como device/EUI/webhook/delivery/connection/queue/URL/erro/
  mensagem são proibidas explicitamente (``InvalidMetricError``);
* ``Service`` é obrigatório e ``TenantId``/``AppId`` devem vir do contexto
  confiável da aplicação/rota (token/config), nunca de query/body;
* além do conjunto completo de dimensões, cada emissão publica um agregado
  com dimensão somente ``Service`` (sem tenant/app) para alarmes públicos.
  Um alarme com dimensão ``TenantId`` não dispara só por ``Service``; use o
  agregado sem tenant ou metric math/SEARCH no dashboard operacional.

A linha JSON é escrita no stdout (coletada pelo Fluent Bit → CloudWatch Logs).
O CloudWatch extrai as métricas a partir do bloco ``_aws``; por isso o parser
JSON do Fluent Bit precisa preservar ``_aws`` no topo do evento.
"""

from __future__ import annotations

import json
import logging
import math
import re
import sys
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any, TextIO

NAMESPACE = "LINX/Application"

DIMENSION_SERVICE = "Service"
DIMENSION_TENANT = "TenantId"
DIMENSION_APP = "AppId"
ALLOWED_DIMENSIONS: tuple[str, ...] = (
    DIMENSION_SERVICE,
    DIMENSION_TENANT,
    DIMENSION_APP,
)

# Lista explícita para mensagens de erro e defesa em profundidade. A validação
# principal é a allowlist ALLOWED_DIMENSIONS; nada fora dela é aceito.
FORBIDDEN_DIMENSIONS: frozenset[str] = frozenset(
    {
        "device",
        "device_id",
        "deviceid",
        "dev_eui",
        "deveui",
        "eui",
        "webhook",
        "webhook_id",
        "webhookid",
        "delivery",
        "delivery_id",
        "deliveryid",
        "connection",
        "connection_id",
        "connectionid",
        "network_connection",
        "network_connection_id",
        "networkconnectionid",
        "queue",
        "queue_name",
        "queuename",
        "url",
        "endpoint",
        "error",
        "error_message",
        "message",
        "payload",
        "topic",
        "routing_key",
    }
)

ALLOWED_UNITS: frozenset[str] = frozenset(
    {
        "Count",
        "Milliseconds",
        "Seconds",
        "Microseconds",
        "Bytes",
        "Kilobytes",
        "Megabytes",
        "Percent",
        "None",
    }
)

_METRIC_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,127}$")
_DIMENSION_VALUE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@/-]{0,127}$")

logger = logging.getLogger(__name__)
_EMF_LOGGER_NAME = "linx.emf"


class InvalidMetricError(ValueError):
    """Métrica/dimensão fora do contrato de observabilidade."""


@dataclass(frozen=True)
class MetricSample:
    """Uma amostra de métrica EMF."""

    name: str
    value: float
    unit: str = "Count"


def validate_dimension_names(names: Iterable[str]) -> None:
    """Aceita somente Service/TenantId/AppId e rejeita a denylist."""
    for name in names:
        if not isinstance(name, str):
            raise InvalidMetricError(f"dimensão inválida: {name!r}")
        if name.lower() in FORBIDDEN_DIMENSIONS:
            raise InvalidMetricError(f"dimensão proibida: {name!r}")
        if name not in ALLOWED_DIMENSIONS:
            raise InvalidMetricError(f"dimensão não permitida: {name!r}")


def _validate_dimension_value(name: str, value: Any) -> str:
    if value is None:
        raise InvalidMetricError(f"dimensão {name} não pode ser nula")
    if not isinstance(value, str):
        value = str(value)
    cleaned = value.strip()
    if not _DIMENSION_VALUE_RE.fullmatch(cleaned):
        raise InvalidMetricError(
            f"valor inválido para dimensão {name}: {value!r}"
        )
    return cleaned


def _validate_metric(sample: MetricSample) -> MetricSample:
    if not isinstance(sample.name, str) or not _METRIC_NAME_RE.fullmatch(
        sample.name
    ):
        raise InvalidMetricError(f"nome de métrica inválido: {sample.name!r}")
    if sample.name in ALLOWED_DIMENSIONS or sample.name.startswith("_"):
        raise InvalidMetricError(
            f"nome de métrica reservado/conflitante: {sample.name!r}"
        )
    if isinstance(sample.value, bool) or not isinstance(
        sample.value, (int, float)
    ):
        raise InvalidMetricError(
            f"valor inválido para métrica {sample.name!r}: {sample.value!r}"
        )
    if not math.isfinite(float(sample.value)):
        raise InvalidMetricError(
            f"valor não finito para métrica {sample.name!r}: {sample.value!r}"
        )
    if sample.unit not in ALLOWED_UNITS:
        raise InvalidMetricError(
            f"unidade inválida para métrica {sample.name!r}: {sample.unit!r}"
        )
    return sample


def _context_dimensions(
    service: Any,
    tenant_id: Any,
    app_id: Any,
) -> dict[str, str]:
    dimensions: dict[str, str] = {
        DIMENSION_SERVICE: _validate_dimension_value(
            DIMENSION_SERVICE, service
        )
    }
    if tenant_id not in (None, ""):
        dimensions[DIMENSION_TENANT] = _validate_dimension_value(
            DIMENSION_TENANT, tenant_id
        )
    if app_id not in (None, ""):
        dimensions[DIMENSION_APP] = _validate_dimension_value(
            DIMENSION_APP, app_id
        )
    validate_dimension_names(dimensions.keys())
    return dimensions


def dimension_sets(
    *,
    service: str,
    tenant_id: str | None = None,
    app_id: str | None = None,
) -> list[list[str]]:
    """Conjuntos de dimensões EMF a publicar para a mesma amostra.

    O conjunto completo usa somente as dimensões presentes e há sempre o
    agregado ``[Service]`` (sem tenant/app) para alarmes que não podem
    depender de uma dimensão de tenant.
    """
    dims = _context_dimensions(service, tenant_id, app_id)
    sets: list[list[str]] = []
    full = [
        name
        for name in (
            DIMENSION_SERVICE,
            DIMENSION_TENANT,
            DIMENSION_APP,
        )
        if name in dims
    ]
    sets.append(full)
    if DIMENSION_TENANT in dims and DIMENSION_APP in dims:
        sets.append([DIMENSION_SERVICE, DIMENSION_TENANT])
        sets.append([DIMENSION_SERVICE, DIMENSION_APP])
    elif DIMENSION_TENANT in dims:
        sets.append([DIMENSION_SERVICE, DIMENSION_TENANT])
    elif DIMENSION_APP in dims:
        sets.append([DIMENSION_SERVICE, DIMENSION_APP])
    aggregate = [DIMENSION_SERVICE]
    if aggregate not in sets:
        sets.append(aggregate)
    # Remove duplicados preservando a ordem.
    unique: list[list[str]] = []
    for item in sets:
        if item not in unique:
            unique.append(item)
    return unique


def build_emf_record(
    service: str,
    metrics: Iterable[MetricSample],
    *,
    tenant_id: str | None = None,
    app_id: str | None = None,
    timestamp_ms: int | None = None,
) -> dict[str, Any]:
    """Monta e valida o documento EMF (sem publicar)."""
    dims = _context_dimensions(service, tenant_id, app_id)
    samples = [_validate_metric(sample) for sample in metrics]
    if not samples:
        raise InvalidMetricError("informe ao menos uma métrica")
    names = [sample.name for sample in samples]
    if len(set(names)) != len(names):
        raise InvalidMetricError("métrica duplicada no mesmo evento EMF")

    metric_definitions = [
        {"Name": sample.name, "Unit": sample.unit} for sample in samples
    ]
    timestamp = (
        int(timestamp_ms)
        if timestamp_ms is not None
        else int(time.time() * 1000)
    )
    dimensions_list = dimension_sets(
        service=dims[DIMENSION_SERVICE],
        tenant_id=dims.get(DIMENSION_TENANT),
        app_id=dims.get(DIMENSION_APP),
    )

    record: dict[str, Any] = {
        "_aws": {
            "Timestamp": timestamp,
            "CloudWatchMetrics": [
                {
                    "Namespace": NAMESPACE,
                    "Dimensions": dimension_names,
                    "Metrics": metric_definitions,
                }
                for dimension_names in dimensions_list
            ],
        }
    }
    # Valores das dimensões e das métricas vivem no root do documento EMF.
    record.update(dims)
    for sample in samples:
        record[sample.name] = sample.value
    return record


def _default_emf_logger() -> logging.Logger:
    emf_logger = logging.getLogger(_EMF_LOGGER_NAME)
    if not any(
        getattr(handler, "_linx_emf_handler", False)
        for handler in emf_logger.handlers
    ):
        handler = logging.StreamHandler(sys.stdout)
        handler._linx_emf_handler = True  # type: ignore[attr-defined]
        handler.setFormatter(logging.Formatter("%(message)s"))
        emf_logger.addHandler(handler)
    emf_logger.setLevel(logging.INFO)
    emf_logger.propagate = False
    return emf_logger


class EmfEmitter:
    """Emissor com contexto fixo de ``Service`` (e tenant/app opcionais).

    Falhas de validação/escrita nunca derrubam o caminho de negócio: são
    logadas como warning e a operação continua.
    """

    def __init__(
        self,
        service: str,
        *,
        tenant_id: str | None = None,
        app_id: str | None = None,
        stream: TextIO | None = None,
        clock: Callable[[], float] = time.time,
        logger_: logging.Logger | None = None,
    ) -> None:
        # Valida o contexto já na construção: configuração inválida falha no
        # boot do serviço, não no meio da ingestão.
        _context_dimensions(service, tenant_id, app_id)
        self.service = service
        self.tenant_id = tenant_id or None
        self.app_id = app_id or None
        self._stream = stream
        self._clock = clock
        self._logger = logger_

    def with_context(
        self,
        *,
        tenant_id: str | None = None,
        app_id: str | None = None,
    ) -> "EmfEmitter":
        return EmfEmitter(
            self.service,
            tenant_id=tenant_id or self.tenant_id,
            app_id=app_id or self.app_id,
            stream=self._stream,
            clock=self._clock,
            logger_=self._logger,
        )

    def _write(self, line: str) -> None:
        if self._stream is not None:
            self._stream.write(line + "\n")
            self._stream.flush()
            return
        if self._logger is not None:
            self._logger.info(line)
            return
        _default_emf_logger().info(line)

    def emit(
        self,
        metrics: Iterable[MetricSample | tuple[str, float, str]],
        *,
        tenant_id: str | None = None,
        app_id: str | None = None,
        timestamp_ms: int | None = None,
    ) -> dict[str, Any] | None:
        """Publica EMF; retorna o registro ou ``None`` se inválido."""
        samples: list[MetricSample] = []
        for item in metrics:
            if isinstance(item, MetricSample):
                samples.append(item)
            else:
                name, value, unit = item
                samples.append(MetricSample(name=name, value=value, unit=unit))
        try:
            record = build_emf_record(
                self.service,
                samples,
                tenant_id=(
                    tenant_id if tenant_id is not None else self.tenant_id
                ),
                app_id=app_id if app_id is not None else self.app_id,
                timestamp_ms=(
                    timestamp_ms
                    if timestamp_ms is not None
                    else int(self._clock() * 1000)
                ),
            )
            self._write(
                json.dumps(record, separators=(",", ":"), ensure_ascii=False)
            )
            return record
        except (InvalidMetricError, TypeError, ValueError) as exc:
            logger.warning("métrica EMF descartada: %s", exc)
            return None

    def emit_metric(
        self,
        name: str,
        value: float,
        unit: str = "Count",
        *,
        tenant_id: str | None = None,
        app_id: str | None = None,
        timestamp_ms: int | None = None,
    ) -> dict[str, Any] | None:
        return self.emit(
            [MetricSample(name=name, value=value, unit=unit)],
            tenant_id=tenant_id,
            app_id=app_id,
            timestamp_ms=timestamp_ms,
        )


def emit_metric(
    service: str,
    name: str,
    value: float,
    unit: str = "Count",
    *,
    tenant_id: str | None = None,
    app_id: str | None = None,
    stream: TextIO | None = None,
) -> dict[str, Any] | None:
    """Atalho para emitir uma métrica avulsa."""
    return EmfEmitter(
        service,
        tenant_id=tenant_id,
        app_id=app_id,
        stream=stream,
    ).emit_metric(name, value, unit)
