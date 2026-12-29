from fastapi.testclient import TestClient

from integration_edge.main import OPENAPI_PATH, app


def test_only_external_routes():
    with TestClient(app) as client:
        response = client.get(OPENAPI_PATH)
    assert response.status_code == 200
    spec = response.json()
    paths = spec["paths"]
    assert paths
    for path in paths:
        assert path.startswith("/api/v1/ext/v1/")
    # O próprio documento não é recurso da API externa.
    assert OPENAPI_PATH not in paths
    assert "/health" not in paths
    assert "/ready" not in paths


def test_no_internal_or_tenant():
    with TestClient(app) as client:
        spec = client.get(OPENAPI_PATH).json()
    serialized = str(spec["paths"])
    assert "/internal" not in serialized
    assert "tenant" not in serialized


def test_external_contract_paths_present():
    with TestClient(app) as client:
        paths = client.get(OPENAPI_PATH).json()["paths"]
    expected = [
        "/api/v1/ext/v1/apps/{app_id}",
        "/api/v1/ext/v1/apps/{app_id}/devices",
        "/api/v1/ext/v1/apps/{app_id}/devices/{dev_eui}",
        "/api/v1/ext/v1/apps/{app_id}/alerts",
        "/api/v1/ext/v1/apps/{app_id}/devices/{dev_eui}/downlinks",
        "/api/v1/ext/v1/apps/{app_id}/devices/{dev_eui}/telemetry",
        "/api/v1/ext/v1/apps/{app_id}/telemetry",
        "/api/v1/ext/v1/apps/{app_id}/webhooks",
        "/api/v1/ext/v1/apps/{app_id}/webhooks/{webhook_id}",
        "/api/v1/ext/v1/apps/{app_id}/webhooks/{webhook_id}/deliveries",
        "/api/v1/ext/v1/apps/{app_id}/webhooks/{webhook_id}/rotate-secret",
        "/api/v1/ext/v1/apps/{app_id}/webhooks/{webhook_id}/deliveries/"
        "{delivery_id}/replay",
        "/api/v1/ext/v1/apps/{app_id}/webhooks/{webhook_id}/dlq",
        "/api/v1/ext/v1/apps/{app_id}/stream/tickets",
        "/api/v1/ext/v1/apps/{app_id}/stream",
    ]
    for path in expected:
        assert path in paths, path


def test_stream_documents_ticket_query_flow():
    with TestClient(app) as client:
        spec = client.get(OPENAPI_PATH).json()
    operation = spec["paths"]["/api/v1/ext/v1/apps/{app_id}/stream"]["get"]
    params = {p["name"]: p for p in operation.get("parameters", [])}
    assert "ticket" in params
    assert params["ticket"]["in"] == "query"
    assert params["ticket"]["required"] is False
    assert "ticket" in operation["description"].lower()
    assert "authorization" in operation["description"].lower()


def test_openapi_is_public():
    with TestClient(app) as client:
        response = client.get(OPENAPI_PATH)
    # Sem Authorization: documento é público e rate-limited por IP no gateway.
    assert response.status_code == 200
