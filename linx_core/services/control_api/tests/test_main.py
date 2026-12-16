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


def test_lifespan_starts_and_stops_container_monitor(monkeypatch):
    from control_api import main as main_module

    started = []
    stopped = []

    class FakeMonitor:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        async def run_forever(self, stop_event):
            started.append(self.kwargs)
            await stop_event.wait()
            stopped.append(True)

    monkeypatch.setattr(main_module, "ContainerDownMonitor", FakeMonitor)
    monkeypatch.setattr(main_module.settings, "mosquitto_admin_host", "mqtt")
    monkeypatch.setattr(
        main_module.settings,
        "tenant_health_monitor_enabled",
        True,
    )

    with TestClient(main_module.app):
        assert len(started) == 1
        assert started[0]["publisher"].host == "mqtt"

    assert stopped == [True]


def test_lifespan_starts_and_stops_downlink_worker(monkeypatch):
    from control_api import main as main_module

    started = []
    stopped = []
    fake_chirpstack = object()

    class FakeWorker:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        async def run_forever(self, stop_event):
            started.append(self.kwargs)
            await stop_event.wait()
            stopped.append(True)

    monkeypatch.setattr(main_module, "DownlinkRetryWorker", FakeWorker)
    monkeypatch.setattr(
        main_module,
        "get_chirpstack_client",
        lambda: fake_chirpstack,
    )
    monkeypatch.setattr(main_module.settings, "downlink_worker_enabled", True)

    with TestClient(main_module.app):
        assert len(started) == 1
        assert started[0]["chirpstack_client"] is fake_chirpstack

    assert stopped == [True]


def test_lifespan_skips_monitor_without_mqtt_host(monkeypatch, caplog):
    from control_api import main as main_module

    started = []

    class FakeMonitor:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        async def run_forever(self, stop_event):
            started.append(self.kwargs)
            await stop_event.wait()

    monkeypatch.setattr(main_module, "ContainerDownMonitor", FakeMonitor)
    monkeypatch.setattr(main_module.settings, "mosquitto_admin_host", "")
    monkeypatch.setattr(
        main_module.settings,
        "tenant_health_monitor_enabled",
        True,
    )

    with caplog.at_level("WARNING", logger="control_api.main"):
        with TestClient(main_module.app):
            assert started == []

    assert "tenant health monitor disabled" in caplog.text
