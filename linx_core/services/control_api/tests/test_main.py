from fastapi.testclient import TestClient

from control_api.main import app


def test_openapi_lists_control_plane_routes(db_session):
    with TestClient(app) as client:
        response = client.get("/openapi.json")
    assert response.status_code == 200
    paths = response.json()["paths"]
    assert "/api/v1/rules" in paths
    assert "/api/v1/device-profile/" in paths
    assert {"get", "post"} <= set(paths["/api/v1/devices"])
    assert "patch" in paths["/api/v1/devices/{device_id}"]
    assert {"get", "post"} <= set(
        paths["/api/v1/tenant/{tenant_id}/applications"]
    )
    assert (
        "post"
        in paths[
            "/api/v1/tenant/{tenant_id}/applications/"
            "{application_id}/provision"
        ]
    )
    assert "get" in paths["/api/v1/tenant/{tenant_id}/jobs/{job_id}"]
    assert "get" in paths["/api/v1/tenant"]
    assert "post" in paths["/api/v1/tenant/"]
    assert {"get", "patch", "delete"} <= set(
        paths["/api/v1/tenant/{tenant_id}"]
    )
    assert {"get", "post"} <= set(paths["/api/v1/tenant/{tenant_id}/members"])
    assert "delete" in paths["/api/v1/tenant/{tenant_id}/members/{user_id}"]

    # Rotas externas (#375) e contrato interno do edge coexistem.
    assert "get" in paths["/api/v1/ext/v1/apps/{app_id}"]
    assert "get" in paths["/api/v1/ext/v1/apps/{app_id}/devices"]
    assert "post" in paths["/api/v1/ext/v1/apps/{app_id}/devices"]
    assert "get" in paths["/internal/v1/apps/{app_id}"]


def test_lifespan_closes_cached_chirpstack_client(monkeypatch):
    from control_api import dependencies as deps

    deps._build_chirpstack_client.cache_clear()
    closed: list[bool] = []

    class FakeClient:
        def __init__(self, *args, **kwargs) -> None:
            return None

        def close(self) -> None:
            closed.append(True)

    monkeypatch.setattr(deps, "ChirpStackClient", FakeClient)
    try:
        deps.get_chirpstack_client()

        with TestClient(app):
            pass

        assert closed == [True]
        assert deps._build_chirpstack_client.cache_info().currsize == 0
    finally:
        deps._build_chirpstack_client.cache_clear()
