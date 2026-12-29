"""Contrato do helper EMF: dimensões fixas, agregado e sem PII."""

from __future__ import annotations

import io
import json

import pytest

from linx_shared.observability.emf import (
    ALLOWED_DIMENSIONS,
    FORBIDDEN_DIMENSIONS,
    NAMESPACE,
    EmfEmitter,
    InvalidMetricError,
    MetricSample,
    build_emf_record,
    dimension_sets,
    validate_dimension_names,
)


def test_record_schema_e_dimensoes_fixas():
    record = build_emf_record(
        "telemetry-consumer",
        [
            MetricSample("IngestProcessed", 3, "Count"),
            MetricSample("IngestLatency", 12.5, "Milliseconds"),
        ],
        tenant_id="11111111-1111-4111-8111-111111111111",
        app_id="22222222-2222-4222-8222-222222222222",
        timestamp_ms=1700000000000,
    )

    assert record["_aws"]["Timestamp"] == 1700000000000
    assert NAMESPACE == "LINX/Application"
    directives = record["_aws"]["CloudWatchMetrics"]
    assert all(item["Namespace"] == NAMESPACE for item in directives)
    dimension_names = {tuple(item["Dimensions"]) for item in directives}
    assert dimension_names == {
        ("Service", "TenantId", "AppId"),
        ("Service", "TenantId"),
        ("Service", "AppId"),
        ("Service",),
    }
    # Root contém valores de dimensão e métricas, nada além disso.
    assert record["Service"] == "telemetry-consumer"
    assert record["TenantId"] == "11111111-1111-4111-8111-111111111111"
    assert record["AppId"] == "22222222-2222-4222-8222-222222222222"
    assert record["IngestProcessed"] == 3
    assert record["IngestLatency"] == 12.5
    assert set(record) == {
        "_aws",
        "Service",
        "TenantId",
        "AppId",
        "IngestProcessed",
        "IngestLatency",
    }
    for directive in directives:
        for dimension in directive["Dimensions"]:
            assert dimension in ALLOWED_DIMENSIONS
        for metric in directive["Metrics"]:
            assert metric["Name"] in {"IngestProcessed", "IngestLatency"}


def test_agregado_sem_tenant_para_alarmes():
    record = build_emf_record(
        "telemetry-edge",
        [MetricSample("WebhookFailed", 1)],
        tenant_id="tenant-a",
        app_id="app-a",
    )
    aggregate = [
        item
        for item in record["_aws"]["CloudWatchMetrics"]
        if item["Dimensions"] == ["Service"]
    ]
    assert len(aggregate) == 1
    assert aggregate[0]["Metrics"][0]["Name"] == "WebhookFailed"
    assert "TenantId" in record
    assert "AppId" in record


@pytest.mark.parametrize(
    "forbidden",
    sorted(
        {
            "Device",
            "DevEui",
            "EUI",
            "Webhook",
            "WebhookId",
            "Delivery",
            "DeliveryId",
            "Connection",
            "ConnectionId",
            "Queue",
            "QueueName",
            "URL",
            "Error",
            "Message",
        }
    ),
)
def test_dimensoes_proibidas_sao_rejeitadas(forbidden):
    # A allowlist já bloqueia qualquer dimensão fora de Service/TenantId/
    # AppId; a denylist cobre também nomes proibidos explicitamente.
    assert forbidden.lower() in FORBIDDEN_DIMENSIONS
    with pytest.raises(InvalidMetricError):
        validate_dimension_names([forbidden])
    with pytest.raises(InvalidMetricError):
        validate_dimension_names([forbidden.lower()])
    with pytest.raises(InvalidMetricError):
        validate_dimension_names(["Service", forbidden])


def test_sem_pii_em_dimensoes_e_valores():
    record = build_emf_record(
        "telemetry-consumer",
        [MetricSample("IngestFailed", 1)],
        tenant_id="tenant-1",
        app_id="app-1",
    )
    serialized = json.dumps(record)
    for forbidden_term in (
        "dev_eui",
        "1122334455667788",
        "https://",
        "secret",
        "message",
        "error_detail",
    ):
        assert forbidden_term not in serialized


def test_valores_de_dimensao_injetados_sao_rejeitados():
    for bad in ("tenant\nnewline", "tenant with space", "tenant;drop"):
        with pytest.raises(InvalidMetricError):
            build_emf_record(
                "svc",
                [MetricSample("X", 1)],
                tenant_id=bad,
            )


def test_metricas_invalidas_rejeitadas():
    with pytest.raises(InvalidMetricError):
        build_emf_record("svc", [])
    with pytest.raises(InvalidMetricError):
        build_emf_record("svc", [MetricSample("X", float("nan"))])
    with pytest.raises(InvalidMetricError):
        build_emf_record("svc", [MetricSample("X", 1, "Bogus")])
    with pytest.raises(InvalidMetricError):
        build_emf_record("svc", [MetricSample("_aws", 1)])
    with pytest.raises(InvalidMetricError):
        build_emf_record("svc", [MetricSample("X", 1), MetricSample("X", 2)])
    with pytest.raises(InvalidMetricError):
        build_emf_record("bad service", [MetricSample("X", 1)])


def test_dimension_sets_apenas_service_quando_sem_contexto_tenant_app():
    assert dimension_sets(service="routing") == [["Service"]]
    assert dimension_sets(service="routing", app_id="app-1") == [
        ["Service", "AppId"],
        ["Service"],
    ]


def test_emitter_escreve_uma_linha_json_e_nao_quebra_em_erro():
    stream = io.StringIO()
    emitter = EmfEmitter(
        "telemetry-edge",
        app_id="app-1",
        stream=stream,
        clock=lambda: 1700000000.0,
    )
    record = emitter.emit_metric("WebhookDelivered", 1, "Count")
    assert record is not None
    lines = stream.getvalue().splitlines()
    assert len(lines) == 1
    parsed = json.loads(lines[0])
    assert parsed["_aws"]["Timestamp"] == 1700000000000
    assert parsed["Service"] == "telemetry-edge"

    # Emissão inválida é descartada com warning, nunca levanta exceção.
    assert emitter.emit_metric("Bad Name", 1) is None
    assert emitter.emit_metric("WebhookDelivered", float("inf")) is None
