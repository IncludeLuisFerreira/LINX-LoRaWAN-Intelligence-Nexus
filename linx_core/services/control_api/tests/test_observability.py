"""Testes da visão operacional read-only (EMF/CloudWatch/filas) (#455)."""

from __future__ import annotations

import io
import json
import uuid
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from fastapi.testclient import TestClient
from linx_shared.auth import ACCESS_TOKEN_AUDIENCE, JWT_ISSUER
from linx_shared.core.exceptions import ExternalServiceError
from linx_shared.models.application import Application
from linx_shared.models.tenant import Tenant
from linx_shared.observability.emf import EmfEmitter

from control_api.dependencies import get_cloudwatch_reader
from control_api.main import app
from control_api.observability.cloudwatch import (
    AwsCredentials,
    CloudWatchMetricsReader,
    MetricPoint,
    MetricQuery,
    MetricResult,
    parse_get_metric_data_xml,
    sigv4_headers,
)
from control_api.observability.queues import (
    QueueMetricsCollector,
    aggregate_by_app,
    emit_queue_metrics,
    map_tenant_queues,
)


class FakeMetricsReader:
    def __init__(self) -> None:
        self.calls: list[tuple[list[MetricQuery], datetime, datetime]] = []
        self.error: Exception | None = None

    def get_metric_data(self, queries, *, start, end):
        self.calls.append((list(queries), start, end))
        if self.error is not None:
            raise self.error
        results: dict[str, MetricResult] = {}
        ts = end - timedelta(minutes=5)
        for query in queries:
            value = 0.0
            if query.metric_name == "IngestProcessed":
                value = 96.0
            elif query.metric_name == "IngestFailed":
                value = 4.0
            elif query.metric_name == "IngestLatency":
                value = 120.0
            elif query.metric_name == "WebhookDelivered":
                value = 10.0
            elif query.metric_name == "WebhookFailed":
                value = 1.0
            elif query.metric_name == "RoutingPublished":
                value = 20.0
            elif query.metric_name == "RoutingFailed":
                value = 0.0
            elif query.metric_name == "EdgeConsumed":
                value = 50.0
            elif query.metric_name == "EdgeRejected":
                value = 1.0
            elif query.metric_name == "StreamGaps":
                value = 0.0
            elif query.metric_name == "QueueLag":
                value = 25.0
            elif query.metric_name == "HTTPCode_Target_5XX_Count":
                value = 1.0
            elif query.metric_name == "RequestCount":
                value = 200.0
            results[query.id] = MetricResult(
                id=query.id,
                points=[MetricPoint(timestamp=ts, value=value)],
            )
        return results


@pytest.fixture
def cloudwatch():
    fake = FakeMetricsReader()

    def override() -> FakeMetricsReader:
        return fake

    app.dependency_overrides[get_cloudwatch_reader] = override
    yield fake
    app.dependency_overrides.pop(get_cloudwatch_reader, None)


def _jwt(
    private_key: str,
    *,
    tenant_id: uuid.UUID | None = None,
    is_admin: bool = False,
    tenant_read: bool = False,
) -> dict[str, str]:
    now = datetime.now(timezone.utc)
    permissions: list[str] = []
    if tenant_id is not None:
        suffix = "read" if tenant_read else "admin"
        permissions = [f"tenant:{tenant_id}:{suffix}"]
    token = jwt.encode(
        {
            "sub": str(uuid.uuid4()),
            "type": "access",
            "is_admin": is_admin,
            "permissions": permissions,
            "iss": JWT_ISSUER,
            "aud": ACCESS_TOKEN_AUDIENCE,
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=10)).timestamp()),
        },
        private_key,
        algorithm="RS256",
    )
    return {"Authorization": f"Bearer {token}"}


def _tenant_with_apps(db_session, name: str, count: int = 1):
    tenant = Tenant(id=uuid.uuid4(), name=name, description="")
    apps = [
        Application(id=uuid.uuid4(), tenant_id=tenant.id, name=f"App {i}")
        for i in range(count)
    ]
    db_session.add_all([tenant, *apps])
    db_session.commit()
    return tenant, apps


def test_cloudwatch_sigv4_headers_e_parametros():
    credentials = AwsCredentials(
        access_key_id="AKIDEXAMPLE",
        secret_access_key="secret",
        session_token="token",
        expiration=datetime.now(timezone.utc) + timedelta(hours=1),
    )
    params = [("Action", "GetMetricData"), ("Version", "2010-08-01")]
    headers = sigv4_headers(
        method="POST",
        host="monitoring.us-east-2.amazonaws.com",
        region="us-east-2",
        service="monitoring",
        body="Action=GetMetricData",
        params=params,
        credentials=credentials,
        now=datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc),
    )
    assert headers["Authorization"].startswith("AWS4-HMAC-SHA256 ")
    assert (
        "Credential=AKIDEXAMPLE/20260102/us-east-2/monitoring/aws4_request"
        in headers["Authorization"]
    )
    assert "x-amz-security-token" in headers["Authorization"]
    assert headers["X-Amz-Date"] == "20260102T030405Z"
    assert headers["X-Amz-Security-Token"] == "token"


def test_cloudwatch_parse_xml_e_consulta_somente_service_app():
    body = (
        '<GetMetricDataResponse xmlns="'
        'http://monitoring.amazonaws.com/doc/2010-08-01/">'
        "<GetMetricDataResult><MetricDataResults><member>"
        "<Id>q0</Id>"
        "<Timestamps><member>2026-01-02T03:00:00Z</member></Timestamps>"
        "<Values><member>5.0</member></Values>"
        "<StatusCode>Complete</StatusCode>"
        "</member></MetricDataResults></GetMetricDataResult>"
        "</GetMetricDataResponse>"
    )
    parsed = parse_get_metric_data_xml(body)
    assert parsed["q0"].points[0].value == 5.0
    assert parsed["q0"].points[0].timestamp == datetime(
        2026, 1, 2, 3, 0, tzinfo=timezone.utc
    )

    captured = {}

    def handler(request):
        captured["body"] = request.content.decode()
        captured["headers"] = dict(request.headers)
        return __import__("httpx").Response(200, text=body)

    import httpx

    client = httpx.Client(transport=httpx.MockTransport(handler))
    reader = CloudWatchMetricsReader(
        region="us-east-2",
        client=client,
        credentials=_StaticCredentials(),
    )
    result = reader.get_metric_data(
        [
            MetricQuery(
                id="q0",
                metric_name="IngestProcessed",
                service="telemetry-consumer",
                app_id=str(uuid.uuid4()),
                stat="Sum",
                period=300,
            )
        ],
        start=datetime(2026, 1, 2, 2, 0, tzinfo=timezone.utc),
        end=datetime(2026, 1, 2, 3, 0, tzinfo=timezone.utc),
    )
    assert result["q0"].points[0].value == 5.0
    payload = captured["body"]
    assert "MetricDataQueries.member.1.Id=q0" in payload
    expected_ns = (
        "MetricDataQueries.member.1.MetricStat.Metric.Namespace="
        "LINX%2FApplication"
    )
    assert expected_ns in payload
    assert "Name=Service" in payload
    assert "Name=AppId" in payload
    assert "TenantId" not in payload
    assert "Dimensions.member.3" not in payload
    assert captured["headers"]["authorization"].startswith("AWS4-HMAC-SHA256 ")


class _StaticCredentials:
    def get(self):
        return AwsCredentials(
            access_key_id="AKIDEXAMPLE",
            secret_access_key="secret",
            expiration=datetime.now(timezone.utc) + timedelta(hours=1),
        )


def test_queues_map_apenas_apps_do_tenant():
    app_a = uuid.uuid4()
    app_b = uuid.uuid4()
    rows = [
        {
            "name": f"linx.telemetry.{app_a}.dlq",
            "messages": 3,
            "messages_ready": 2,
            "messages_unacknowledged": 1,
        },
        {
            "name": f"linx.telemetry.{app_a}",
            "messages": 10,
            "messages_ready": 8,
            "messages_unacknowledged": 2,
        },
        {
            "name": f"linx.telemetry.{app_b}",
            "messages": 99,
            "messages_ready": 90,
            "messages_unacknowledged": 9,
        },
        {"name": "linx.telemetry.audit", "messages": 1},
    ]
    mapped = map_tenant_queues(rows, [app_a])
    assert [item.kind for item in mapped] == ["dlq", "main"]
    assert all(item.app_id == str(app_a) for item in mapped)
    assert all(
        "linx.telemetry." + str(app_b) not in item.name for item in mapped
    )

    aggregate = aggregate_by_app(mapped)
    assert aggregate[str(app_a)] == (13, 10, 3, 10)


def test_emit_queue_metrics_usa_dimensoes_fixas_sem_fila():
    app_id = uuid.uuid4()
    tenant_id = uuid.uuid4()
    rows = [
        {
            "name": f"linx.telemetry.{app_id}",
            "messages": 4,
            "messages_ready": 3,
            "messages_unacknowledged": 1,
        }
    ]
    queues = map_tenant_queues(rows, [app_id])
    stream = io.StringIO()
    emitter = EmfEmitter("control-api", stream=stream)
    emit_queue_metrics(tenant_id=tenant_id, queues=queues, emitter=emitter)
    records = [json.loads(line) for line in stream.getvalue().splitlines()]
    assert records
    for record in records:
        assert record["Service"] == "control-api"
        assert record["TenantId"] == str(tenant_id)
        assert record["AppId"] == str(app_id)
        dimension_names = {
            dim
            for directive in record["_aws"]["CloudWatchMetrics"]
            for dim in directive["Dimensions"]
        }
        assert dimension_names <= {"Service", "TenantId", "AppId"}
        serialized = json.dumps(record)
        assert "linx.telemetry." not in serialized
        assert "QueueName" not in serialized
        assert "webhook" not in serialized.lower()


def test_cross_tenant_negado_antes_cloudwatch(
    db_session, jwt_private_key, cloudwatch
):
    tenant_a, _ = _tenant_with_apps(db_session, "A")
    tenant_b, _ = _tenant_with_apps(db_session, "B")
    client = TestClient(app)

    response = client.get(
        f"/api/v1/tenant/{tenant_b.id}/observability/slo",
        headers=_jwt(jwt_private_key, tenant_id=tenant_a.id),
    )
    assert response.status_code == 403
    assert cloudwatch.calls == []

    response = client.get(
        f"/api/v1/tenant/{uuid.uuid4()}/observability/slo",
        headers=_jwt(jwt_private_key, tenant_id=tenant_a.id),
    )
    assert response.status_code == 404
    assert cloudwatch.calls == []

    response = client.get(f"/api/v1/tenant/{tenant_a.id}/observability/slo")
    assert response.status_code == 401
    assert cloudwatch.calls == []


def test_identidade_em_query_e_rejeitada(
    db_session, jwt_private_key, cloudwatch
):
    tenant, apps = _tenant_with_apps(db_session, "A")
    client = TestClient(app)
    headers = _jwt(jwt_private_key, tenant_id=tenant.id, tenant_read=True)

    response = client.get(
        f"/api/v1/tenant/{tenant.id}/observability/metrics",
        params={"app_id": str(apps[0].id)},
        headers=headers,
    )
    assert response.status_code == 422
    assert cloudwatch.calls == []

    response = client.get(
        f"/api/v1/tenant/{tenant.id}/observability/metrics",
        params={"tenant_id": str(tenant.id)},
        headers=headers,
    )
    assert response.status_code == 422
    assert cloudwatch.calls == []


def test_slo_e_metricas_filtram_por_apps_do_tenant(
    db_session, jwt_private_key, cloudwatch
):
    tenant_a, apps_a = _tenant_with_apps(db_session, "A", count=2)
    _tenant_b, _apps_b = _tenant_with_apps(db_session, "B", count=1)
    client = TestClient(app)
    headers = _jwt(jwt_private_key, tenant_id=tenant_a.id, tenant_read=True)

    response = client.get(
        f"/api/v1/tenant/{tenant_a.id}/observability/slo",
        params={"service": "telemetry-consumer"},
        headers=headers,
    )
    assert response.status_code == 200
    body = response.json()
    assert body["tenant_id"] == str(tenant_a.id)
    by_name = {item["name"]: item for item in body["slos"]}
    assert by_name["ingest_success_rate"]["status"] == "breach"
    assert by_name["ingest_success_rate"]["value"] == pytest.approx(0.96)
    assert by_name["ingest_latency_avg_ms"]["status"] == "ok"
    assert by_name["ingest_dlq_free"]["status"] == "ok"

    assert cloudwatch.calls
    for queries, _start, _end in cloudwatch.calls:
        assert queries
        for query in queries:
            assert query.service == "telemetry-consumer"
            assert query.app_id in {str(item.id) for item in apps_a}
            assert query.metric_name in {
                "IngestProcessed",
                "IngestFailed",
                "IngestLatency",
                "IngestDeadLettered",
            }

    cloudwatch.calls.clear()
    response = client.get(
        f"/api/v1/tenant/{tenant_a.id}/observability/metrics",
        params={
            "metric": "IngestProcessed",
            "service": "telemetry-consumer",
            "window_minutes": 60,
        },
        headers=headers,
    )
    assert response.status_code == 200
    body = response.json()
    assert body["metric"] == "IngestProcessed"
    assert body["service"] == "telemetry-consumer"
    # Duas apps do tenant A, 96 cada -> soma 192. App do tenant B não entra.
    assert body["points"][0]["value"] == 192.0
    assert cloudwatch.calls
    for query in cloudwatch.calls[-1][0]:
        assert query.app_id in {str(item.id) for item in apps_a}


def test_metricas_validam_metric_service_e_backend_indisponivel(
    db_session, jwt_private_key, cloudwatch
):
    tenant, _apps = _tenant_with_apps(db_session, "A")
    client = TestClient(app)
    headers = _jwt(jwt_private_key, tenant_id=tenant.id, tenant_read=True)

    response = client.get(
        f"/api/v1/tenant/{tenant.id}/observability/metrics",
        params={"metric": "NaoExiste"},
        headers=headers,
    )
    assert response.status_code == 422

    response = client.get(
        f"/api/v1/tenant/{tenant.id}/observability/metrics",
        params={"metric": "IngestProcessed", "service": "routing"},
        headers=headers,
    )
    assert response.status_code == 422

    cloudwatch.error = ExternalServiceError(
        service="cloudwatch", operation="get_metric_data", message="segredo"
    )
    response = client.get(
        f"/api/v1/tenant/{tenant.id}/observability/slo",
        headers=headers,
    )
    assert response.status_code == 503
    assert response.json()["detail"] == "Observability backend unavailable"
    assert "segredo" not in response.text


def test_queues_endpoint_isolamento_e_read_only(
    db_session, jwt_private_key, rabbitmq
):
    tenant_a, apps_a = _tenant_with_apps(db_session, "A")
    tenant_b, apps_b = _tenant_with_apps(db_session, "B")
    app_a = apps_a[0].id
    app_b = apps_b[0].id
    rabbitmq.queues = [
        {
            "name": f"linx.telemetry.{app_a}",
            "messages": 5,
            "messages_ready": 4,
            "messages_unacknowledged": 1,
        },
        {
            "name": f"linx.telemetry.{app_b}",
            "messages": 50,
            "messages_ready": 50,
            "messages_unacknowledged": 0,
        },
    ]
    client = TestClient(app)
    headers = _jwt(jwt_private_key, tenant_id=tenant_a.id, tenant_read=True)

    # Cross-tenant é negado antes de consultar o RabbitMQ.
    calls = {"n": 0}
    original = rabbitmq.list_queues

    def tracked():
        calls["n"] += 1
        return original()

    rabbitmq.list_queues = tracked
    response = client.get(
        f"/api/v1/tenant/{tenant_b.id}/observability/queues",
        headers=_jwt(jwt_private_key, tenant_id=tenant_a.id),
    )
    assert response.status_code == 403
    assert calls["n"] == 0

    response = client.get(
        f"/api/v1/tenant/{tenant_a.id}/observability/queues",
        headers=headers,
    )
    assert response.status_code == 200
    body = response.json()
    assert calls["n"] == 1
    assert body["total_depth"] == 5
    assert body["total_lag"] == 4
    assert all(item["app_id"] == str(app_a) for item in body["queues"])

    response = client.get(
        f"/api/v1/tenant/{tenant_a.id}/observability/queues",
        params={"app_id": str(app_b)},
        headers=headers,
    )
    assert response.status_code == 422
    assert calls["n"] == 1

    response = client.post(
        f"/api/v1/tenant/{tenant_a.id}/observability/slo",
        headers=headers,
    )
    assert response.status_code == 405


def test_slo_cobre_lag_de_fila_e_5xx_alb(
    db_session, jwt_private_key, cloudwatch
):
    tenant, _apps = _tenant_with_apps(db_session, "A")
    client = TestClient(app)
    headers = _jwt(jwt_private_key, tenant_id=tenant.id, tenant_read=True)

    response = client.get(
        f"/api/v1/tenant/{tenant.id}/observability/slo",
        headers=headers,
    )
    assert response.status_code == 200
    by_name = {item["name"]: item for item in response.json()["slos"]}
    assert by_name["queue_lag_max"]["status"] == "ok"
    assert by_name["queue_lag_max"]["value"] == pytest.approx(25.0)
    assert by_name["http_5xx_rate"]["status"] == "ok"
    assert by_name["http_5xx_rate"]["value"] == pytest.approx(
        1.0 / 201.0, abs=1e-6
    )

    queries = [query for call in cloudwatch.calls for query in call[0]]
    assert any(
        query.metric_name == "QueueLag" and query.service == "control-api"
        for query in queries
    )
    alb_queries = [query for query in queries if query.expression]
    assert {query.metric_name for query in alb_queries} == {
        "HTTPCode_Target_5XX_Count",
        "RequestCount",
    }
    assert all(
        "AWS/ApplicationELB" in (query.expression or "")
        and "SEARCH(" in (query.expression or "")
        for query in alb_queries
    )


class _SessionCtx:
    def __init__(self, session):
        self._session = session

    def __enter__(self):
        return self._session

    def __exit__(self, *args):
        return False


def test_coletor_periodico_amostra_filas_de_todos_os_tenants(
    db_session, rabbitmq
):
    tenant_a, apps_a = _tenant_with_apps(db_session, "A")
    tenant_b, apps_b = _tenant_with_apps(db_session, "B")
    app_a = apps_a[0].id
    app_b = apps_b[0].id
    rabbitmq.queues = [
        {
            "name": f"linx.telemetry.{app_a}",
            "messages": 7,
            "messages_ready": 6,
            "messages_unacknowledged": 1,
        },
        {
            "name": f"linx.telemetry.{app_b}",
            "messages": 2,
            "messages_ready": 2,
            "messages_unacknowledged": 0,
        },
    ]
    stream = io.StringIO()
    collector = QueueMetricsCollector(
        session_factory=lambda: _SessionCtx(db_session),
        rabbitmq=rabbitmq,
        interval_seconds=60.0,
        emitter=EmfEmitter("control-api", stream=stream),
    )
    assert collector.sample_once() == 2
    records = [
        json.loads(line)
        for line in stream.getvalue().splitlines()
        if line.strip()
    ]
    tenants = {
        record["TenantId"] for record in records if "TenantId" in record
    }
    assert tenants == {str(tenant_a.id), str(tenant_b.id)}
    metrics = {
        metric["Name"]
        for record in records
        for directive in record["_aws"]["CloudWatchMetrics"]
        for metric in directive["Metrics"]
    }
    assert {"QueueDepth", "QueueLag", "QueueReady", "QueueUnacked"} <= metrics

    rabbitmq.error = ExternalServiceError("rabbitmq", "get_queues", "down")
    assert collector.sample_once() == 0


def test_lifespan_inicia_e_encerra_amostragem_de_filas(monkeypatch):
    from control_api import main as main_module

    started = []
    stopped = []

    class FakeCollector:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        async def run_forever(self, stop_event):
            started.append(self.kwargs)
            await stop_event.wait()
            stopped.append(True)

    monkeypatch.setattr(main_module, "QueueMetricsCollector", FakeCollector)
    monkeypatch.setattr(
        main_module.settings,
        "observability_queue_sampling_enabled",
        True,
    )
    with TestClient(main_module.app):
        assert len(started) == 1
    assert stopped == [True]
