# Container Down Event (#111) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Publicar `{"app_id": "<uuid>"}` em `linx/events/container_down` quando um tenant ficar 60s sem responder `GET /health`, registrando o evento no log do SaaS.

**Architecture:** Um worker async no `control_api` consulta `application_instances`, monitora `/health` via `httpx2` e publica via `paho-mqtt` com QoS 1/retain `false`. O estado de queda é mantido por `app_id` em memória para publicar uma única vez por incidente e resetar ao voltar a ficar saudável.

**Tech Stack:** Python 3.12, FastAPI lifespan, SQLAlchemy, `httpx2`, `paho-mqtt`, pytest.

**Spec:** `docs/superpowers/specs/2026-12-16-issue-111-container-down-design.md`

## Global Constraints

- Tópico MQTT exato: `linx/events/container_down`.
- Payload exato: `{"app_id": "<uuid>"}` (somente `app_id`).
- QoS `1`, retain `false`.
- Saudável somente quando `GET http://{host}:{port}/health` retorna HTTP `200`.
- Publicar somente quando `now - down_since >= 60s`; não repetir enquanto a mesma queda continuar.
- Resetar o estado ao receber HTTP `200`; nova queda deve poder publicar de novo após novo período de 60s.
- Não criar migration nem alterar `ApplicationInstance.status`.
- Não adicionar dependências: reutilizar `httpx2`, `paho-mqtt` e `asyncio`.
- Reutilizar configuração `MOSQUITTO_ADMIN_*` para conexão TLS/credenciais MQTT.
- Código do `control_api`: Python >= 3.12, linhas <= 79, `black`/`isort`/`flake8`/`mypy` conforme `linx_core/services/control_api/pyproject.toml`.
- Testes não podem esperar 60s reais; usar relógio, probe e publisher injetáveis.
- `TENANT_HEALTH_MONITOR_HOST` default no código: `127.0.0.1`; no Compose: `host.docker.internal` com `extra_hosts: ["host.docker.internal:host-gateway"]`.
- Não iniciar o monitor se `tenant_health_monitor_enabled` for falso ou `mosquitto_admin_host` estiver vazio.

## Review Focus

- Probe que estoura timeout ou levanta erro de conexão deve contar como falha e não derrubar o ciclo/other tenants; teste no Task 1.
- Sequência falha por 59s → saudável → falha por 59s não pode publicar; teste no Task 1.
- Falha de publicação MQTT não pode marcar o incidente como publicado; próximo ciclo deve tentar novamente; teste no Task 2/1.
- `instance.host` vazio deve usar `default_host`; instância sem host resolvível, sem porta ou não `running` deve ser ignorada; teste no Task 1.
- App removida do banco durante uma queda deve ter estado podado e não impedir futuras apps; teste no Task 1.

---

### Task 1: Monitor core + settings

**Files:**
- Modify: `linx_core/services/control_api/src/control_api/config.py`
- Create: `linx_core/services/control_api/src/control_api/container_monitor.py`
- Test: `linx_core/services/control_api/tests/test_container_monitor.py`

**Interfaces:**
- Consumes: `ControleSettings` em `control_api.config`, `ApplicationInstance`, `SessionLocal`, `linx_shared.logging` logger padrão.
- Produces:
  - `CONTAINER_DOWN_TOPIC = "linx/events/container_down"`
  - `MonitoredTenant(app_id: UUID, host: str, port: int)` com propriedade `health_url: str` retornando `http://{host}:{port}/health`.
  - `ContainerDownPublisher` Protocol com `publish_container_down(self, app_id: str) -> bool`.
  - `load_monitored_tenants(session: Session, *, default_host: str) -> list[MonitoredTenant]`.
  - `ContainerDownMonitor(session_factory, publisher, *, threshold_seconds=None, timeout_seconds=None, interval_seconds=None, host=None, now=None, probe=None)` com `check_once(*, now=None, tenants=None) -> None` e `async run_forever(stop_event: asyncio.Event) -> None`.
  - Campos novos em `ControleSettings`:
    - `tenant_health_monitor_enabled: bool = False`
    - `tenant_health_monitor_interval_seconds: float = 10.0`
    - `tenant_health_monitor_timeout_seconds: float = 5.0`
    - `tenant_health_monitor_down_threshold_seconds: float = 60.0`
    - `tenant_health_monitor_host: str = "127.0.0.1"`

- [ ] **Step 1: Write failing tests for settings, discovery, state machine and pruning**

Create `linx_core/services/control_api/tests/test_container_monitor.py` with helpers/fakes and tests:

```python
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from linx_shared.models.application import Application
from linx_shared.models.application_instance import ApplicationInstance
from linx_shared.models.tenant import Tenant

from control_api.container_monitor import (
    CONTAINER_DOWN_TOPIC,
    ContainerDownMonitor,
    MonitoredTenant,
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


def _monitor(publisher, clock, healthy=False, probe_calls=None):
    return ContainerDownMonitor(
        session_factory=lambda: None,
        publisher=publisher,
        threshold_seconds=60.0,
        timeout_seconds=5.0,
        interval_seconds=10.0,
        host="127.0.0.1",
        now=clock,
        probe=lambda url, timeout: healthy,
    )
```

Add tests covering:
- `test_monitor_publishes_once_after_60s` — at t=0 and t=59 unhealthy no publish; at t=60 publish once `{"app_id"}`; t=70 still unhealthy no second publish.
- `test_healthy_probe_resets_down_state` — 30s unhealthy, then healthy, then 59s unhealthy no publish, then 60s unhealthy publishes once.
- `test_quick_blip_does_not_publish` — 30s unhealthy then healthy then 30s unhealthy no publish.
- `test_probe_exception_is_unhealthy` — probe raises `RuntimeError`, still reaches publish after 60s and cycle does not crash.
- `test_probe_timeout_and_non_200_are_unhealthy` — monitor passes configured timeout to probe; `probe` returning `False` (simulating timeout/HTTP 500) publishes after 60s only when the failure is continuous.
- `test_probe_failure_does_not_stop_other_tenants` — two tenants in the same cycle; first probe raises, second still evaluated and can publish after its own 60s.
- `test_publish_failure_is_retried_next_cycle` — publisher returns `False` at t=60 (state stays unpublished), then `True` at t=70 (publishes once); no duplicate on t=80.
- `test_monitor_skips_non_running_and_missing_port_via_discovery` — create Tenant/Application rows and `ApplicationInstance` with `status="pending"`, `status="running", port=None`, `status="running", port=9000, host=None`, and `status="running", port=9001, host="explicit-host"`; `load_monitored_tenants` with `default_host="tenant-host"` returns only the two running/port rows, with hosts `tenant-host` and `explicit-host` respectively.
- `test_state_is_pruned_when_tenant_removed` — after publishing for tenant A, call `check_once(tenants=[])`; then same app_id is not tracked (assert internally via behavior with `monitor._states` or by verifying a fresh tenant with same app_id can publish after 60s).
- `test_settings_defaults_and_react_to_env` — instantiate `ControleSettings` using existing test env, assert defaults `enabled is False`, `interval == 10.0`, `timeout == 5.0`, `threshold == 60.0`, `host == "127.0.0.1"`; assert monitor can override values via constructor.
- `test_monitor_encodes_topic_and_payload_contract` — assert `CONTAINER_DOWN_TOPIC == "linx/events/container_down"`, `MonitoredTenant(...).health_url` is `http://tenant-host:9000/health`, and publisher receives `str(app_id)`.

For discovery tests use existing `db_session` fixture; insert `Tenant(name="T", description="")`, `Application(tenant_id=tenant.id, name="A")`, then `ApplicationInstance(app_id=app.id, status=..., host=..., port=...)`. Remember status values are lowercase.

- [ ] **Step 2: Run tests to verify failure**

Run: `cd linx_core && poetry -C services/control_api run pytest tests/test_container_monitor.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'control_api.container_monitor'` (and config fields missing after module exists).

- [ ] **Step 3: Implement settings in `control_api/config.py`**

Add the five fields near the rule-sync settings. Add the three float fields to `_validate_positive_float` validator list. Add a `tenant_health_monitor_host` validator that strips whitespace:

```python
@field_validator("tenant_health_monitor_host")
@classmethod
def _normalize_tenant_health_monitor_host(cls, value: str) -> str:
    return (value or "").strip()
```

Keep `tenant_health_monitor_enabled` boolean default `False` (opt-in).

- [ ] **Step 4: Implement `control_api/container_monitor.py` core**

Use `dataclasses`, `datetime`/`timezone`, `logging`, `uuid.UUID`, `sqlalchemy.select`, `httpx2`, `asyncio`. Implement:

- `MonitoredTenant` as frozen dataclass; `health_url` property.
- `load_monitored_tenants(session, *, default_host)` selecting `ApplicationInstance.status == "running"` and `ApplicationInstance.port.is_not(None)`; resolve host as `(instance.host or "").strip() or default_host.strip()`; skip rows with empty resolved host; return `MonitoredTenant(app_id=instance.app_id, host=resolved_host, port=instance.port)`.
- `_probe_health(url: str, timeout: float) -> bool`: `httpx2.Client(timeout=timeout).get(url)` inside try/except `(httpx2.HTTPError, OSError, ValueError)`; return `response.status_code == 200`; on exception return `False`. Ensure client close.
- `ContainerDownMonitor.__init__`: if option is `None`, read corresponding `settings` values; store `_states: dict[str, _DownState]` where `_DownState` has `down_since: datetime` and `published: bool = False`; default `now` = `datetime.now(timezone.utc)`; default `probe` = `_probe_health`.
- `check_once(*, now=None, tenants=None)`:
  - if `tenants is None`: use `session = self._session_factory()` in try/finally close and call `load_monitored_tenants(session, default_host=self._host)`; close session safely.
  - current = `now or self._now()` (normalize timezone? tests use aware UTC; production uses aware UTC; compare directly).
  - desired = set of `str(t.app_id)`.
  - For each tenant: probe `self._probe(tenant.health_url, self._timeout_seconds)`.
    - Healthy: if state existed, log info `tenant_healthy app_id=%s` and delete state.
    - Unhealthy: get/create state with `down_since=current, published=False`; if not `published` and `(current - down_since).total_seconds() >= self._threshold_seconds`, call `publisher.publish_container_down(str(tenant.app_id))`; if truthy set `published=True` and log warning `container_down app_id=%s down_since=%s` with ISO timestamp; if falsy log error and leave `published=False` so next cycle retries.
  - Prune states whose key not in desired.
  - Do not let one tenant probe failure abort the loop.
- `async run_forever(stop_event)`: while not set, `await asyncio.to_thread(self.check_once)` in try/except logging exception; then `await asyncio.wait_for(stop_event.wait(), timeout=self._interval_seconds)` catching `TimeoutError` and continuing. Include module `logger = logging.getLogger(__name__)`.

- [ ] **Step 5: Run tests to verify pass**

Run: `cd linx_core && poetry -C services/control_api run pytest tests/test_container_monitor.py -v`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add linx_core/services/control_api/src/control_api/config.py \
  linx_core/services/control_api/src/control_api/container_monitor.py \
  linx_core/services/control_api/tests/test_container_monitor.py
git commit -m "feat(backend): add tenant health monitor state machine (#111)"
```

---

### Task 2: Paho MQTT publisher for `container_down`

**Files:**
- Modify: `linx_core/services/control_api/src/control_api/container_monitor.py`
- Test: `linx_core/services/control_api/tests/test_container_monitor.py`

**Interfaces:**
- Consumes: `CONTAINER_DOWN_TOPIC` from Task 1; `paho.mqtt.client`.
- Produces:
  - `PahoContainerDownPublisher(host: str, port: int, username: str, password: str, *, use_tls: bool = True, ca_cert: str | None = None, timeout: float = 5.0)` implementing `publish_container_down(self, app_id: str) -> bool`; stores `self.host = host` for wiring/test inspection.
  - On success returns `True` only after publish confirmation; on connection/publish error or timeout returns `False` and logs error, never raises.

- [ ] **Step 1: Write failing publisher tests**

Add tests to `test_container_monitor.py` using a fake paho module like `tests/test_mqtt_admin.py` (monkeypatch `sys.modules["paho"]`, `"paho.mqtt"`, `"paho.mqtt.client"`). Fake client records `username_pw_set`, `tls_set`, `connect_async`, `publish`, `loop_start`, `loop_stop`, `disconnect`, and invokes `on_connect` with success or failure. Tests:
- `test_publisher_publishes_topic_payload_qos1_retain_false` — success connect; assert `publish` called with `CONTAINER_DOWN_TOPIC`, `json.dumps({"app_id": app_id})`, `qos=1`, `retain=False`; returns `True`; `tls_set` called with `ca_certs="ca.crt"`; username/password set.
- `test_publisher_returns_false_on_connection_rejection` — fake on_connect failure; returns `False`; does not publish; disconnect/loop_stop called.
- `test_publisher_returns_false_on_timeout_or_exception` — publish wait raises/timeout or `connect_async` raises; returns `False`; no exception escapes; resources cleaned up.

- [ ] **Step 2: Run publisher tests to verify failure**

Run: `cd linx_core && poetry -C services/control_api run pytest tests/test_container_monitor.py -k publisher -v`
Expected: FAIL because `PahoContainerDownPublisher` does not exist yet.

- [ ] **Step 3: Implement `PahoContainerDownPublisher`**

In `container_monitor.py`, import `json`, `secrets` (if generating client id), `threading` maybe, and import paho lazily inside method (existing `mqtt_admin.py` pattern). Use `mqtt.CallbackAPIVersion.VERSION2`, client id `f"linx-container-monitor-{secrets.token_hex(4)}"`. Configure `username_pw_set` when username set; `tls_set(ca_certs=self._ca_cert or None)` when `use_tls`; `connect_async(self._host, self._port, keepalive=int(self._timeout))`; `loop_start`; wait on a `threading.Event` set by `on_connect` with `self._timeout`; if CONNACK failure or timeout return `False`. Publish with `client.publish(CONTAINER_DOWN_TOPIC, json.dumps({"app_id": app_id}), qos=1, retain=False)`; call `info.wait_for_publish(timeout=self._timeout)`; return `True` if published, else log and return `False`. Always cancel/cleanup `loop_stop`/`disconnect` in `finally`, swallowing cleanup errors with log. Catch all exceptions in `publish_container_down`, log `logger.exception`, return `False`.

- [ ] **Step 4: Run tests to verify pass**

Run: `cd linx_core && poetry -C services/control_api run pytest tests/test_container_monitor.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add linx_core/services/control_api/src/control_api/container_monitor.py \
  linx_core/services/control_api/tests/test_container_monitor.py
git commit -m "feat(backend): publish container_down over MQTT QoS 1 (#111)"
```

---

### Task 3: Wire monitor into `control_api` lifespan and deployment config

**Files:**
- Modify: `linx_core/services/control_api/src/control_api/main.py`
- Modify: `linx_core/services/control_api/tests/test_main.py`
- Modify: `linx_core/docker-compose.yml`
- Modify: `linx_core/control_api.env.example`
- Modify: `linx_core/services/control_api/README.md`

**Interfaces:**
- Consumes: `ContainerDownMonitor`, `PahoContainerDownPublisher` and config fields from Tasks 1-2; `SessionLocal` from `linx_shared.db.base`; existing `stop_event` lifecycle in `lifespan`.
- Produces: monitor task started only when `settings.tenant_health_monitor_enabled` and `settings.mosquitto_admin_host` are truthy; task stopped/cancelled at shutdown; Compose/env documentation.

- [ ] **Step 1: Write failing lifespan wiring test**

Add to `linx_core/services/control_api/tests/test_main.py`:

```python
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
        main_module.settings, "tenant_health_monitor_enabled", True
    )

    with TestClient(main_module.app):
        assert len(started) == 1
        assert started[0]["publisher"].host == "mqtt"

    assert stopped == [True]
```

Also add `test_lifespan_skips_monitor_without_mqtt_host` setting `mosquitto_admin_host=""` and asserting `started == []` (use fresh list; monkeypatch settings). Ensure `PahoContainerDownPublisher` exposes `host` attribute for the fake assertion, or adjust test to assert constructor kwarg in monitor kwargs? Since main passes `publisher=PahoContainerDownPublisher(...)`; simplest add `self.host = host` attr in Task 2 publisher or test `isinstance`/not assert. Plan: Task 2 publisher stores `self.host = host`; test asserts `started[0]["publisher"].host == "mqtt"`.

- [ ] **Step 2: Run wiring tests to verify failure**

Run: `cd linx_core && poetry -C services/control_api run pytest tests/test_main.py -k container_monitor -v`
Expected: FAIL because monitor is not wired into lifespan yet.

- [ ] **Step 3: Wire monitor into `control_api/main.py` lifespan**

In `lifespan`:
- Add `monitor_task = None`.
- Inside entered lifespan, after rule-sync task setup, if `settings.tenant_health_monitor_enabled and settings.mosquitto_admin_host`:
  - import `SessionLocal` from `linx_shared.db.base`; import `ContainerDownMonitor` and `PahoContainerDownPublisher` from `control_api.container_monitor`.
  - construct publisher with `host=settings.mosquitto_admin_host`, `port=settings.mosquitto_admin_port`, `username=settings.mosquitto_admin_username`, `password=settings.mosquitto_admin_password`, `use_tls=settings.mosquitto_admin_use_tls`, `ca_cert=settings.mosquitto_admin_ca_cert`, `timeout=settings.mosquitto_admin_timeout_seconds`.
  - construct `ContainerDownMonitor(session_factory=SessionLocal, publisher=publisher, threshold_seconds=settings.tenant_health_monitor_down_threshold_seconds, timeout_seconds=settings.tenant_health_monitor_timeout_seconds, interval_seconds=settings.tenant_health_monitor_interval_seconds, host=settings.tenant_health_monitor_host)`.
  - `monitor_task = asyncio.create_task(monitor.run_forever(stop_event))` and log info `"tenant health monitor enabled"`.
- In `finally`, after existing rule-sync task stop logic, stop `monitor_task`: `await asyncio.wait_for(monitor_task, timeout=5.0)` catching `TimeoutError` and cancelling. Keep cleanup safe when task is `None`. Do not block process if monitor raises during shutdown.
- Keep `ContainerDownMonitor` and `PahoContainerDownPublisher` importable at module level for `monkeypatch.setattr(main_module, ...)`; importing them at top is fine because paho is imported lazily inside publisher method.

- [ ] **Step 4: Update Compose and env documentation**

In `linx_core/docker-compose.yml`, under `control_api`:
- Add `extra_hosts: ["host.docker.internal:host-gateway"]`.
- Add environment entries:
  - `TENANT_HEALTH_MONITOR_ENABLED=${TENANT_HEALTH_MONITOR_ENABLED:-false}`
  - `TENANT_HEALTH_MONITOR_INTERVAL_SECONDS=${TENANT_HEALTH_MONITOR_INTERVAL_SECONDS:-10}`
  - `TENANT_HEALTH_MONITOR_TIMEOUT_SECONDS=${TENANT_HEALTH_MONITOR_TIMEOUT_SECONDS:-5}`
  - `TENANT_HEALTH_MONITOR_DOWN_THRESHOLD_SECONDS=${TENANT_HEALTH_MONITOR_DOWN_THRESHOLD_SECONDS:-60}`
  - `TENANT_HEALTH_MONITOR_HOST=${TENANT_HEALTH_MONITOR_HOST:-host.docker.internal}`
- Document same variables and the fact monitor reuses `MOSQUITTO_ADMIN_*` in `linx_core/control_api.env.example`; add a short section to `linx_core/services/control_api/README.md` describing discovery, topic/payload/QoS, and manual verification caveat (host-gateway in Compose; `127.0.0.1` in host mode).

- [ ] **Step 5: Run tests and checks**

Run:
```bash
cd linx_core
poetry -C services/control_api run pytest tests/test_main.py tests/test_container_monitor.py -q
poetry -C services/control_api run black --check src tests
poetry -C services/control_api run isort --check-only src tests
poetry -C services/control_api run flake8 src tests
poetry -C services/control_api run mypy src tests
```
Expected: PASS; black/isort/flake8/mypy exit 0.

- [ ] **Step 6: Commit**

```bash
git add linx_core/services/control_api/src/control_api/main.py \
  linx_core/services/control_api/tests/test_main.py \
  linx_core/docker-compose.yml \
  linx_core/control_api.env.example \
  linx_core/services/control_api/README.md
git commit -m "feat(backend): wire tenant health monitor into control_api (#111)"
```

---

### Task 4: Full validation and manual scenario documentation

**Files:**
- No runtime files; run tests/lint and document verification in PR/README if needed.

**Interfaces:**
- Consumes: implementation from Tasks 1-3.
- Produces: verified test results and exact manual verification commands for the 60s outage.

- [ ] **Step 1: Run full control_api test suite and quality checks**

Run:
```bash
cd linx_core
poetry -C services/control_api run pytest -q
poetry -C services/control_api run black --check src tests
poetry -C services/control_api run isort --check-only src tests
poetry -C services/control_api run flake8 src tests
poetry -C services/control_api run mypy src tests
```
Expected: all tests/lint/type checks PASS.

- [ ] **Step 2: Manual scenario (Docker/Compose)**

1. Ensure `MOSQUITTO_ADMIN_*` is configured in the control_api environment and monitor enabled.
2. Subscribe to `linx/events/container_down` using `mosquitto_sub` with admin credentials and `--cafile` from the broker certs, QoS 1.
3. Create an application and confirm its `ApplicationInstance` is `running` with a reachable `GET /health` returning 200.
4. Stop the tenant container (`docker stop linx-app-<app_id>`), wait more than 60s plus `TENANT_HEALTH_MONITOR_INTERVAL_SECONDS` (default 10s), and confirm exactly one payload `{"app_id":"<uuid>"}` on the topic.
5. Confirm the `control_api` log has `container_down app_id=<uuid> down_since=<iso>`.
6. Start the container again, confirm `/health` returns 200, stop it again and confirm a new event is published only after another 60s.
7. In Compose, verify `control_api` uses `TENANT_HEALTH_MONITOR_HOST=host.docker.internal` with `extra_hosts: host-gateway`; in host mode use `127.0.0.1`.

- [ ] **Step 3: Commit any final doc-only adjustments (if made)**

```bash
git add <only your changed files>
git commit -m "docs(backend): document container_down verification (#111)"
```
