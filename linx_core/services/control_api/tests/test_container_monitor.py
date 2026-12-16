import json
import sys
import types
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

import httpx2
import pytest
from linx_shared.models.application import Application
from linx_shared.models.application_instance import ApplicationInstance
from linx_shared.models.tenant import Tenant

from control_api.container_monitor import (
    CONTAINER_DOWN_TOPIC,
    ContainerDownMonitor,
    MonitoredTenant,
    PahoContainerDownPublisher,
    _probe_health,
    load_monitored_tenants,
)


class FakePublisher:
    def __init__(self, result=True):
        self.result = result
        self.published = []

    def publish_container_down(self, app_id: str) -> bool:
        self.published.append(app_id)
        return self.result


class FakeClock:
    def __init__(self):
        self.current = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def __call__(self):
        return self.current

    def advance(self, seconds: int):
        self.current += timedelta(seconds=seconds)


def _tenant(app_id=None, host="tenant-host", port=9000):
    return MonitoredTenant(
        app_id=app_id or uuid4(),
        host=host,
        port=port,
    )


def _monitor(publisher, clock, probe, *, timeout=5.0):
    return ContainerDownMonitor(
        session_factory=lambda: None,
        publisher=publisher,
        threshold_seconds=60.0,
        timeout_seconds=timeout,
        interval_seconds=10.0,
        host="127.0.0.1",
        now=clock,
        probe=probe,
    )


def test_monitor_publishes_once_after_60s():
    publisher = FakePublisher()
    clock = FakeClock()
    tenant = _tenant()
    healthy = {"value": False}
    monitor = _monitor(
        publisher,
        clock,
        lambda url, timeout: healthy["value"],
    )

    monitor.check_once(now=clock(), tenants=[tenant])
    clock.advance(59)
    monitor.check_once(now=clock(), tenants=[tenant])
    assert publisher.published == []

    clock.advance(1)
    monitor.check_once(now=clock(), tenants=[tenant])
    assert publisher.published == [str(tenant.app_id)]

    clock.advance(10)
    monitor.check_once(now=clock(), tenants=[tenant])
    assert publisher.published == [str(tenant.app_id)]


def test_healthy_probe_resets_down_state():
    publisher = FakePublisher()
    clock = FakeClock()
    tenant = _tenant()
    healthy = {"value": False}
    monitor = _monitor(
        publisher,
        clock,
        lambda url, timeout: healthy["value"],
    )

    monitor.check_once(now=clock(), tenants=[tenant])
    clock.advance(30)
    healthy["value"] = True
    monitor.check_once(now=clock(), tenants=[tenant])
    healthy["value"] = False
    monitor.check_once(now=clock(), tenants=[tenant])

    clock.advance(59)
    monitor.check_once(now=clock(), tenants=[tenant])
    assert publisher.published == []

    clock.advance(1)
    monitor.check_once(now=clock(), tenants=[tenant])
    assert publisher.published == [str(tenant.app_id)]


def test_quick_blip_does_not_publish():
    publisher = FakePublisher()
    clock = FakeClock()
    tenant = _tenant()
    healthy = {"value": False}
    monitor = _monitor(
        publisher,
        clock,
        lambda url, timeout: healthy["value"],
    )

    monitor.check_once(now=clock(), tenants=[tenant])
    clock.advance(30)
    healthy["value"] = True
    monitor.check_once(now=clock(), tenants=[tenant])
    healthy["value"] = False
    clock.advance(30)
    monitor.check_once(now=clock(), tenants=[tenant])

    assert publisher.published == []


def test_probe_exception_is_unhealthy():
    publisher = FakePublisher()
    clock = FakeClock()
    tenant = _tenant()

    def probe(url, timeout):
        raise RuntimeError("connection refused")

    monitor = _monitor(publisher, clock, probe)

    monitor.check_once(now=clock(), tenants=[tenant])
    clock.advance(60)
    monitor.check_once(now=clock(), tenants=[tenant])

    assert publisher.published == [str(tenant.app_id)]


def test_probe_timeout_and_non_200_are_unhealthy():
    publisher = FakePublisher()
    clock = FakeClock()
    tenant = _tenant()
    observed_timeouts = []

    def probe(url, timeout):
        observed_timeouts.append(timeout)
        return False

    monitor = _monitor(
        publisher,
        clock,
        probe,
        timeout=2.5,
    )

    monitor.check_once(now=clock(), tenants=[tenant])
    clock.advance(59)
    monitor.check_once(now=clock(), tenants=[tenant])
    assert publisher.published == []

    clock.advance(1)
    monitor.check_once(now=clock(), tenants=[tenant])
    assert publisher.published == [str(tenant.app_id)]
    assert observed_timeouts == [2.5, 2.5, 2.5]


def test_probe_failure_does_not_stop_other_tenants():
    publisher = FakePublisher()
    clock = FakeClock()
    first = _tenant(host="first-host", port=9000)
    second = _tenant(host="second-host", port=9001)

    def probe(url, timeout):
        if "first-host" in url:
            raise RuntimeError("boom")
        return False

    monitor = _monitor(publisher, clock, probe)

    monitor.check_once(now=clock(), tenants=[first, second])
    clock.advance(60)
    monitor.check_once(now=clock(), tenants=[first, second])

    assert publisher.published == [
        str(first.app_id),
        str(second.app_id),
    ]


def test_publish_failure_is_retried_next_cycle():
    publisher = FakePublisher(result=False)
    clock = FakeClock()
    tenant = _tenant()
    monitor = _monitor(
        publisher,
        clock,
        lambda url, timeout: False,
    )

    monitor.check_once(now=clock(), tenants=[tenant])
    clock.advance(60)
    monitor.check_once(now=clock(), tenants=[tenant])
    assert publisher.published == [str(tenant.app_id)]

    publisher.result = True
    clock.advance(10)
    monitor.check_once(now=clock(), tenants=[tenant])
    assert publisher.published == [
        str(tenant.app_id),
        str(tenant.app_id),
    ]

    clock.advance(10)
    monitor.check_once(now=clock(), tenants=[tenant])
    assert publisher.published == [
        str(tenant.app_id),
        str(tenant.app_id),
    ]


def test_monitor_skips_non_running_and_missing_port_via_discovery(
    db_session,
):
    tenant = Tenant(name="T", description="")
    db_session.add(tenant)
    db_session.flush()
    app_pending = Application(
        tenant_id=tenant.id,
        name="pending-app",
    )
    app_no_port = Application(
        tenant_id=tenant.id,
        name="no-port-app",
    )
    app_fallback = Application(
        tenant_id=tenant.id,
        name="fallback-app",
    )
    app_explicit = Application(
        tenant_id=tenant.id,
        name="explicit-app",
    )
    db_session.add_all([app_pending, app_no_port, app_fallback, app_explicit])
    db_session.flush()
    db_session.add_all(
        [
            ApplicationInstance(
                app_id=app_pending.id,
                status="pending",
                host="explicit-host",
                port=9002,
            ),
            ApplicationInstance(
                app_id=app_no_port.id,
                status="running",
                host="explicit-host",
                port=None,
            ),
            ApplicationInstance(
                app_id=app_fallback.id,
                status="running",
                host=None,
                port=9000,
            ),
            ApplicationInstance(
                app_id=app_explicit.id,
                status="running",
                host="explicit-host",
                port=9001,
            ),
        ]
    )
    db_session.commit()

    tenants = load_monitored_tenants(
        db_session,
        default_host="tenant-host",
    )

    assert {(t.app_id, t.host, t.port) for t in tenants} == {
        (app_fallback.id, "tenant-host", 9000),
        (app_explicit.id, "explicit-host", 9001),
    }


def test_load_skips_tenant_without_resolvable_host(db_session, caplog):
    tenant = Tenant(name="NoHost", description="")
    db_session.add(tenant)
    db_session.flush()
    application = Application(tenant_id=tenant.id, name="no-host-app")
    db_session.add(application)
    db_session.flush()
    db_session.add(
        ApplicationInstance(
            app_id=application.id,
            status="running",
            host="  ",
            port=9000,
        )
    )
    db_session.commit()

    with caplog.at_level("WARNING", logger="control_api.container_monitor"):
        tenants = load_monitored_tenants(db_session, default_host="")

    assert tenants == []
    assert str(application.id) in caplog.text


def test_monitor_timestamps_failure_after_probe():
    publisher = FakePublisher()
    clock = FakeClock()
    tenant = _tenant()
    probe_calls = {"count": 0}

    def probe(url, timeout):
        probe_calls["count"] += 1
        if probe_calls["count"] == 1:
            clock.advance(100)
        return False

    monitor = _monitor(publisher, clock, probe)

    monitor.check_once(tenants=[tenant])
    assert monitor._states[str(tenant.app_id)].down_since == clock()

    clock.advance(59)
    monitor.check_once(tenants=[tenant])
    assert publisher.published == []

    clock.advance(1)
    monitor.check_once(tenants=[tenant])
    assert publisher.published == [str(tenant.app_id)]


def test_state_is_pruned_when_tenant_removed():
    publisher = FakePublisher()
    clock = FakeClock()
    tenant = _tenant()
    monitor = _monitor(
        publisher,
        clock,
        lambda url, timeout: False,
    )

    monitor.check_once(now=clock(), tenants=[tenant])
    clock.advance(60)
    monitor.check_once(now=clock(), tenants=[tenant])
    assert publisher.published == [str(tenant.app_id)]

    monitor.check_once(now=clock(), tenants=[])
    assert str(tenant.app_id) not in monitor._states
    monitor.check_once(now=clock(), tenants=[tenant])

    clock.advance(59)
    monitor.check_once(now=clock(), tenants=[tenant])
    assert publisher.published == [str(tenant.app_id)]
    clock.advance(1)
    monitor.check_once(now=clock(), tenants=[tenant])
    assert publisher.published == [
        str(tenant.app_id),
        str(tenant.app_id),
    ]


def test_settings_defaults_and_react_to_env(monkeypatch):
    from control_api.config import ControleSettings

    settings = ControleSettings()
    assert settings.tenant_health_monitor_enabled is False
    assert settings.tenant_health_monitor_interval_seconds == 10.0
    assert settings.tenant_health_monitor_timeout_seconds == 5.0
    assert settings.tenant_health_monitor_down_threshold_seconds == 60.0
    assert settings.tenant_health_monitor_host == "127.0.0.1"

    monkeypatch.setenv("TENANT_HEALTH_MONITOR_HOST", "  custom-host  ")
    updated = ControleSettings()
    assert updated.tenant_health_monitor_host == "custom-host"


def test_monitor_encodes_topic_and_payload_contract():
    publisher = FakePublisher()
    clock = FakeClock()
    app_id = uuid4()
    tenant = MonitoredTenant(
        app_id=app_id,
        host="tenant-host",
        port=9000,
    )
    monitor = _monitor(
        publisher,
        clock,
        lambda url, timeout: False,
    )

    assert CONTAINER_DOWN_TOPIC == "linx/events/container_down"
    assert tenant.health_url == "http://tenant-host:9000/health"

    monitor.check_once(now=clock(), tenants=[tenant])
    clock.advance(60)
    monitor.check_once(now=clock(), tenants=[tenant])

    assert publisher.published == [str(app_id)]


class _PublishInfo:
    def __init__(
        self,
        published: bool,
        *,
        rc: int = 0,
        wait_error: str | None = None,
    ) -> None:
        self._published = published
        self.rc = rc
        self.wait_error = wait_error

    def wait_for_publish(self, timeout=None) -> None:
        if self.wait_error is not None:
            raise RuntimeError(self.wait_error)

    def is_published(self) -> bool:
        return self._published


class _ReasonCode:
    def __init__(self, value: int = 0) -> None:
        self.value = value
        self.is_failure = value != 0


class FakePahoClient:
    mode = "success"
    instances: list["FakePahoClient"] = []

    def __init__(self, *args, **kwargs) -> None:
        self.on_connect: Any = None
        self.username: str | None = None
        self.password: str | None = None
        self.tls_ca_certs: Any = "unset"
        self.connect_args: tuple[Any, ...] | None = None
        self.publish_calls: list[dict[str, Any]] = []
        self.loop_stopped = False
        self.disconnected = False
        FakePahoClient.instances.append(self)

    def username_pw_set(self, username, password) -> None:
        self.username = username
        self.password = password

    def tls_set(self, ca_certs=None) -> None:
        self.tls_ca_certs = ca_certs

    def connect_async(self, host, port, keepalive=60) -> None:
        if self.mode == "connect_exception":
            raise OSError("broker offline")
        self.connect_args = (host, port, keepalive)

    def loop_start(self) -> None:
        if self.mode == "connect_timeout":
            return
        if self.mode == "auth":
            self.on_connect(self, None, {}, _ReasonCode(135), properties=None)
            return
        self.on_connect(self, None, {}, _ReasonCode(0), properties=None)

    def publish(self, topic, payload, qos=0, retain=False):
        self.publish_calls.append(
            {
                "topic": topic,
                "payload": payload,
                "qos": qos,
                "retain": retain,
            }
        )
        if self.mode == "publish_timeout":
            return _PublishInfo(False)
        if self.mode == "publish_wait_error":
            return _PublishInfo(False, wait_error="timeout")
        if self.mode == "publish_rc_error":
            return _PublishInfo(False, rc=1)
        return _PublishInfo(True)

    def loop_stop(self) -> None:
        self.loop_stopped = True

    def disconnect(self) -> None:
        self.disconnected = True


@pytest.fixture
def fake_paho(monkeypatch):
    paho = types.ModuleType("paho")
    mqtt_module = types.ModuleType("paho.mqtt")
    client_module = types.ModuleType("paho.mqtt.client")

    class CallbackAPIVersion:
        VERSION2 = 2

    client_module.Client = FakePahoClient
    client_module.CallbackAPIVersion = CallbackAPIVersion
    client_module.MQTT_ERR_SUCCESS = 0
    mqtt_module.client = client_module
    paho.mqtt = mqtt_module
    monkeypatch.setitem(sys.modules, "paho", paho)
    monkeypatch.setitem(sys.modules, "paho.mqtt", mqtt_module)
    monkeypatch.setitem(sys.modules, "paho.mqtt.client", client_module)
    FakePahoClient.mode = "success"
    FakePahoClient.instances.clear()
    return FakePahoClient


def _publisher(ca_cert="ca.crt") -> PahoContainerDownPublisher:
    return PahoContainerDownPublisher(
        "mqtt",
        8883,
        "linx-admin",
        "admin-pass",
        use_tls=True,
        ca_cert=ca_cert,
        timeout=1.0,
    )


def test_publisher_publishes_topic_payload_qos1_retain_false(fake_paho):
    app_id = str(uuid4())
    publisher = _publisher()

    assert publisher.publish_container_down(app_id) is True

    fake = fake_paho.instances[-1]
    assert fake.username == "linx-admin"
    assert fake.password == "admin-pass"
    assert fake.tls_ca_certs == "ca.crt"
    assert fake.connect_args == ("mqtt", 8883, 1)
    assert fake.publish_calls == [
        {
            "topic": CONTAINER_DOWN_TOPIC,
            "payload": json.dumps({"app_id": app_id}),
            "qos": 1,
            "retain": False,
        }
    ]
    assert fake.loop_stopped is True
    assert fake.disconnected is True


def test_publisher_returns_false_on_connection_rejection(fake_paho):
    fake_paho.mode = "auth"

    assert _publisher().publish_container_down("app-1") is False

    fake = fake_paho.instances[-1]
    assert fake.publish_calls == []
    assert fake.loop_stopped is True
    assert fake.disconnected is True


def test_publisher_returns_false_on_timeout_or_exception(fake_paho):
    fake_paho.mode = "connect_timeout"
    assert _publisher().publish_container_down("app-1") is False
    assert fake_paho.instances[-1].disconnected is True

    fake_paho.mode = "publish_timeout"
    assert _publisher().publish_container_down("app-1") is False
    assert fake_paho.instances[-1].loop_stopped is True

    fake_paho.mode = "connect_exception"
    assert _publisher().publish_container_down("app-1") is False


def test_publisher_handles_paho_wait_error_and_rc_error(fake_paho, caplog):
    fake_paho.mode = "publish_wait_error"
    with caplog.at_level("ERROR", logger="control_api.container_monitor"):
        assert _publisher().publish_container_down("app-1") is False
    assert "MQTT publish failed" in caplog.text
    assert fake_paho.instances[-1].loop_stopped is True

    caplog.clear()
    fake_paho.mode = "publish_rc_error"
    with caplog.at_level("ERROR", logger="control_api.container_monitor"):
        assert _publisher().publish_container_down("app-1") is False
    assert "MQTT publish rc=1" in caplog.text


def test_probe_health_only_200_is_healthy(monkeypatch):
    import control_api.container_monitor as monitor_module

    calls = []

    class FakeClient:
        def __init__(self, timeout):
            calls.append(("timeout", timeout))

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url):
            calls.append(("url", url))
            return types.SimpleNamespace(status_code=200)

    monkeypatch.setattr(monitor_module.httpx2, "Client", FakeClient)

    assert _probe_health("http://tenant:9000/health", 2.5) is True
    assert calls == [
        ("timeout", 2.5),
        ("url", "http://tenant:9000/health"),
    ]


def test_probe_health_non_200_and_errors_are_unhealthy(monkeypatch):
    import control_api.container_monitor as monitor_module

    class FakeClient:
        mode = "500"

        def __init__(self, timeout):
            return None

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url):
            if self.mode == "timeout":
                raise httpx2.ReadTimeout("timeout")
            if self.mode == "oserror":
                raise OSError("offline")
            return types.SimpleNamespace(status_code=500)

    monkeypatch.setattr(monitor_module.httpx2, "Client", FakeClient)

    assert _probe_health("http://tenant:9000/health", 1.0) is False
    FakeClient.mode = "timeout"
    assert _probe_health("http://tenant:9000/health", 1.0) is False
    FakeClient.mode = "oserror"
    assert _probe_health("http://tenant:9000/health", 1.0) is False
