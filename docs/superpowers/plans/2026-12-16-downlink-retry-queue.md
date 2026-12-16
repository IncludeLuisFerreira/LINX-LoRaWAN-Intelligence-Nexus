# Downlink Retry + Queue Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Tornar o envio de downlinks do frontend ao ChirpStack confiável, persistindo falhas em `downlink_queue` e reprocessando-as com backoff.

**Architecture:** O `control_api` mantém o contrato atual `POST /api/v1/downlinks` → `DownlinkService` → adapter do provedor → `ChirpStackClient.enqueue()` via gRPC. O serviço tenta o envio imediato; falhas transitórias são gravadas em `downlink_queue` no Postgres do `control_api` e drenadas por um worker assíncrono no lifespan, com claim atômico, backoff exponencial e estados `pending/sent/failed`. As rotas JWT, externa e interna usam o mesmo serviço.

**Tech Stack:** Python 3.12+, FastAPI, SQLAlchemy 2, Alembic, PostgreSQL, pytest, `ChirpStackClient` gRPC existente.

**Spec:** `docs/superpowers/specs/2026-12-16-downlink-retry-queue-design.md`

## Global Constraints

- Manter o contrato do frontend: `POST /api/v1/downlinks` retorna `202 {"status": "queued"}` mesmo quando o downlink vai para a fila.
- Preservar os bytes originais do payload em `downlink_queue.payload` (`LargeBinary`), sem converter para texto/base64 no armazenamento.
- Respeitar os padrões do repositório: `black`/`isort` com `line-length = 79`, mypy e flake8 do `control_api`.
- Não alterar o modal nem `client/frontend/src/services/downlink.ts`.
- Defaults de configuração: `DOWNLINK_WORKER_ENABLED=true`, `DOWNLINK_WORKER_INTERVAL_SECONDS=30`, `DOWNLINK_MAX_ATTEMPTS=3`, `DOWNLINK_BACKOFF_SECONDS=2`, `DOWNLINK_BACKOFF_MAX_SECONDS=30`, `DOWNLINK_CLAIM_TTL_SECONDS=30`.
- Toda alteração de schema precisa de migration Alembic na cadeia do `control_api`.

## Review Focus

- ChirpStack indisponível no POST: a resposta deve ser `202 queued` e o item deve existir em `downlink_queue` com status `pending`, não `502` nem descarte.
- Payload binário com bytes `0x00`/`0xff`: deve chegar byte a byte ao retry, sem corrupção por JSON/texto.
- Falha intermitente do provedor: o worker deve respeitar backoff, não marcar `sent` antes do sucesso e não perder o item.
- Processo reiniciado/múltiplos ciclos: o claim atômico deve evitar entrega duplicada concorrente e respeitar o lease.
- Provedor que não suporta downlink (`GenericIngestAdapter`): deve falhar imediatamente sem entrar em loop de retry.

---

### Task 1: Modelo `DownlinkQueue`, migration e configuração base

**Files:**
- Modify: `linx_core/services/control_api/src/control_api/models.py`
- Create: `linx_core/services/control_api/migrations/versions/0006_create_downlink_queue.py`
- Test: `linx_core/services/control_api/tests/test_downlink_queue_model.py`

**Interfaces:**
- Produces: `control_api.models.DownlinkQueue` com colunas `id`, `tenant_id`,
  `application_id`, `network_connection_id`, `dev_eui`, `payload` (`bytes`),
  `f_port`, `confirmed`, `status`, `attempts`, `last_error`, `scheduled_at`,
  `sent_at`, `created_at`.

- [ ] **Step 1: Write the failing model test**

Create `linx_core/services/control_api/tests/test_downlink_queue_model.py`:

```python
from datetime import datetime, timezone
from uuid import uuid4

from linx_shared.models.application import Application
from linx_shared.models.tenant import Tenant

from control_api.models import DownlinkQueue


def test_downlink_queue_preserves_binary_payload_and_defaults(db_session):
    tenant = Tenant(id=uuid4(), name="ACME")
    application = Application(
        id=uuid4(), tenant_id=tenant.id, name="Fábrica"
    )
    db_session.add_all([tenant, application])
    db_session.commit()

    row = DownlinkQueue(
        tenant_id=tenant.id,
        application_id=application.id,
        dev_eui="1122334455667788",
        payload=b"\x00\x01\xff",
        f_port=10,
        confirmed=True,
        scheduled_at=datetime.now(timezone.utc),
    )
    db_session.add(row)
    db_session.commit()
    db_session.refresh(row)

    assert row.status == "pending"
    assert row.attempts == 0
    assert row.payload == b"\x00\x01\xff"
    assert row.sent_at is None
    assert row.last_error is None
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `poetry -C linx_core/services/control_api run pytest tests/test_downlink_queue_model.py -q`

Expected: FAIL com `ImportError: cannot import name 'DownlinkQueue'`.

- [ ] **Step 3: Implement `DownlinkQueue` and the Alembic migration**

In `models.py`, import `LargeBinary` and add the model following the existing
`RuleDeletion` pattern. Use `String(16)` for `dev_eui`, `String(20)` for `status`,
`Integer` for `f_port`/`attempts`, `Boolean` for `confirmed`, `LargeBinary` for
`payload`, `Text` for `last_error`, and timezone-aware `DateTime` for
`scheduled_at`/`sent_at`/`created_at`. FKs: `tenant.id`/`application.id` with
`ondelete="CASCADE"`; `network_connections.id` with `ondelete="SET NULL"`.
`status` defaults to `"pending"` (`server_default="pending"`), `attempts` to `0`,
`confirmed` to `false`; add `CheckConstraint("status IN ('pending','sent','failed')", name="ck_downlink_queue_status")`.
Index `tenant_id`, `application_id`, and a composite lookup index on
`(status, scheduled_at)` named `ix_downlink_queue_status_scheduled_at`.

Create `migrations/versions/0006_create_downlink_queue.py` with revision
`f6a7b8c9d0e1`, `down_revision = "e5f6a7b8c9d0"`, creating the same table with
`sa.LargeBinary()`, FKs, defaults and indexes; implement `downgrade()` dropping
indexes then table.

- [ ] **Step 4: Run the model test and migration check**

Run: `poetry -C linx_core/services/control_api run pytest tests/test_downlink_queue_model.py -q`

Expected: PASS.

If Postgres is available:
Run: `poetry -C linx_core/services/control_api run alembic upgrade head`

Expected: migration `f6a7b8c9d0e1` applied without error.

- [ ] **Step 5: Commit**

```bash
git add linx_core/services/control_api/src/control_api/models.py \
  linx_core/services/control_api/migrations/versions/0006_create_downlink_queue.py \
  linx_core/services/control_api/tests/test_downlink_queue_model.py
git commit -m "feat(control-api): adiciona tabela downlink_queue (#96)"
```

---

### Task 2: Configuração e fallback do `DownlinkService` para a fila

**Files:**
- Modify: `linx_core/services/control_api/src/control_api/config.py`
- Modify: `linx_core/services/control_api/src/control_api/services/downlink_service.py`
- Modify: `linx_core/services/control_api/tests/test_downlink_service.py`
- Modify: `linx_core/services/control_api/tests/test_downlinks.py`

**Interfaces:**
- Consumes: `DownlinkQueue` do Task 1.
- Produces: `DownlinkService.__init__(*, max_attempts: int | None = None, backoff_seconds: float | None = None, backoff_max_seconds: float | None = None, now: Callable[[], datetime] | None = None)`.
- Produces em `ControleSettings`: `downlink_worker_enabled`, `downlink_worker_interval_seconds`, `downlink_max_attempts`, `downlink_backoff_seconds`, `downlink_backoff_max_seconds`, `downlink_claim_ttl_seconds`.

- [ ] **Step 1: Write failing service tests**

In `test_downlink_service.py`, add tests:

```python
from datetime import datetime, timedelta, timezone
from sqlalchemy import select
from control_api.models import DownlinkQueue


def test_chirpstack_failure_enqueues_pending_with_original_payload(
    db_session, application, chirpstack
):
    db_session.add(_device(application.id))
    db_session.commit()
    chirpstack.enqueue_error = ExternalServiceError(
        "chirpstack", "enqueue", "boom"
    )
    fixed = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
    service = DownlinkService(
        max_attempts=3,
        backoff_seconds=2.0,
        backoff_max_seconds=30.0,
        now=lambda: fixed,
    )

    response = service.enqueue(
        db_session, chirpstack, application.id, DEV_EUI, DATA, 10, True
    )

    assert response.status == "queued"
    row = db_session.scalar(select(DownlinkQueue))
    assert row is not None
    assert row.status == "pending"
    assert row.attempts == 1
    assert row.payload == DATA
    assert row.f_port == 10
    assert row.confirmed is True
    assert row.dev_eui == DEV_EUI
    assert row.application_id == application.id
    assert row.tenant_id == application.tenant_id
    assert row.last_error == "boom"
    assert row.scheduled_at == fixed + timedelta(seconds=2)


def test_chirpstack_failure_at_max_attempts_marks_failed(
    db_session, application, chirpstack
):
    db_session.add(_device(application.id))
    db_session.commit()
    chirpstack.enqueue_error = ExternalServiceError(
        "chirpstack", "enqueue", "boom"
    )

    DownlinkService(max_attempts=1).enqueue(
        db_session, chirpstack, application.id, DEV_EUI, DATA, 1, False
    )

    row = db_session.scalar(select(DownlinkQueue))
    assert row.status == "failed"
    assert row.sent_at is None
```

In `test_downlinks.py`, replace `test_enqueue_downlink_chirpstack_failure_returns_502`
with `test_enqueue_downlink_chirpstack_failure_returns_202_and_queues`:
post the same payload with `enqueue_error` set, assert `response.status_code == 202`
and `response.json() == {"status": "queued"}`.

- [ ] **Step 2: Run the tests to verify they fail**

Run: `poetry -C linx_core/services/control_api run pytest tests/test_downlink_service.py tests/test_downlinks.py -q`

Expected: FAIL — `DownlinkService` não aceita os novos parâmetros / rota ainda responde `502`.

- [ ] **Step 3: Implement settings and fallback**

Add the six fields to `ControleSettings` in `config.py` with the defaults from
Global Constraints.

In `downlink_service.py`, add the constructor parameters storing settings
fallbacks, a `_now` callable defaulting to `datetime.now(timezone.utc)`, and:

```python
def _backoff(self, attempts: int) -> timedelta:
    seconds = min(
        self._backoff_seconds * (2 ** max(attempts - 1, 0)),
        self._backoff_max_seconds,
    )
    return timedelta(seconds=seconds)
```

In `enqueue`, after resolving `connection` and `adapter`:
- Keep `ProviderUnsupportedOperation` → `HTTPException(400)`.
- On `ExternalServiceError`/`ProviderError`, compute message
  (`getattr(exc, "message", str(exc))`), set `attempts = 1`, determine
  `status = "failed" if attempts >= self._max_attempts else "pending"`, create
  `DownlinkQueue` with `tenant_id=application.tenant_id`,
  `application_id=application.id`,
  `network_connection_id=getattr(connection, "id", None)`,
  `payload=data`, `f_port=f_port`, `confirmed=confirmed`, `attempts=attempts`,
  `status=status`, `last_error=message[:2000]`,
  `scheduled_at=self._now() + self._backoff(attempts)`; `db.add(row)`,
  `db.commit()`; log warning; return `DownlinkResponse(status="queued")`.
- On success, return `DownlinkResponse(status="queued")` as today.

Do not catch `HTTPException`; keep the existing 404 checks unchanged.

- [ ] **Step 4: Run focused tests and fix regressions**

Run: `poetry -C linx_core/services/control_api run pytest tests/test_downlink_service.py tests/test_downlinks.py tests/test_external_downlinks.py -q`

Expected: PASS (atualize apenas as expectativas antigas de `502` para `202` + fila).

- [ ] **Step 5: Commit**

```bash
git add linx_core/services/control_api/src/control_api/config.py \
  linx_core/services/control_api/src/control_api/services/downlink_service.py \
  linx_core/services/control_api/tests/test_downlink_service.py \
  linx_core/services/control_api/tests/test_downlinks.py
git commit -m "feat(control-api): enfileira downlink quando ChirpStack falha (#108)"
```

---

### Task 3: Worker `DownlinkRetryWorker`

**Files:**
- Create: `linx_core/services/control_api/src/control_api/downlink_worker.py`
- Create: `linx_core/services/control_api/tests/test_downlink_worker.py`

**Interfaces:**
- Consumes: `DownlinkQueue`, `get_adapter`, settings do Task 2.
- Produces: `DownlinkRetryWorker(chirpstack_client=None, session_factory=SessionLocal, max_attempts=None, backoff_seconds=None, backoff_max_seconds=None, claim_ttl_seconds=None, now=None)` com métodos `claim_downlink(downlink_id, session) -> bool`, `deliver(downlink_id, session) -> DownlinkQueue`, `retry_pending(session) -> int`, `retry_once() -> int`, `async run_forever(stop_event)`.

- [ ] **Step 1: Write failing worker tests**

Create `test_downlink_worker.py` with fixtures creating tenant/application/device
and a `DownlinkQueue` row. Cover:

```python
def test_deliver_success_marks_sent(db_session, queued, chirpstack):
    fixed = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
    worker = DownlinkRetryWorker(
        chirpstack_client=chirpstack,
        session_factory=lambda: db_session,
        max_attempts=3,
        now=lambda: fixed,
    )
    worker.deliver(queued.id, db_session)
    db_session.refresh(queued)
    assert queued.status == "sent"
    assert queued.sent_at == fixed
    assert queued.last_error is None
    assert chirpstack.enqueued == [
        (queued.dev_eui, b"\x00\x01\xff", 10, True)
    ]


def test_deliver_failure_keeps_pending_with_backoff(
    db_session, queued, chirpstack
):
    fixed = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
    chirpstack.enqueue_error = ExternalServiceError(
        "chirpstack", "enqueue", "boom"
    )
    worker = DownlinkRetryWorker(
        chirpstack_client=chirpstack,
        session_factory=lambda: db_session,
        max_attempts=3,
        backoff_seconds=2.0,
        now=lambda: fixed,
    )
    worker.deliver(queued.id, db_session)
    db_session.refresh(queued)
    assert queued.status == "pending"
    assert queued.attempts == 1
    assert queued.scheduled_at == fixed + timedelta(seconds=2)
    assert "boom" in queued.last_error
```

Add tests asserting:
- failure at `max_attempts` marks `failed` and `sent_at is None`;
- `retry_pending` skips a row whose `scheduled_at` is future and returns `0`;
- `claim_downlink` returns `True` once then `False`;
- a provider raising `ProviderUnsupportedOperation` marks `failed` without waiting for `max_attempts` (use `monkeypatch` on `control_api.downlink_worker.get_adapter` returning a fake adapter that raises it);
- `retry_once` with a session factory returns the number of attempted due rows.

- [ ] **Step 2: Run tests to verify they fail**

Run: `poetry -C linx_core/services/control_api run pytest tests/test_downlink_worker.py -q`

Expected: FAIL com `ModuleNotFoundError: control_api.downlink_worker`.

- [ ] **Step 3: Implement the worker**

Create `downlink_worker.py`:

- Imports: `asyncio`, `logging`, `datetime/timedelta/timezone`, `UUID`, `SessionLocal`, `or_/select/update`, `NetworkConnection`, `get_adapter`, `ProviderUnsupportedOperation`, `DownlinkQueue`, `settings`.
- Constructor stores `chirpstack_client`, `session_factory`, limits/backoff and
  `_now`; expose `_backoff(attempts)` as in `DownlinkService`.
- `claim_downlink`: `UPDATE downlink_queue SET scheduled_at = now + claim_ttl WHERE id = :id AND status = 'pending' AND scheduled_at <= now RETURNING id`, commit and return whether a row was returned (same pattern as `RuleSyncService.claim_rule`).
- `deliver`: select row with `with_for_update()`; if missing raise `LookupError`; if status != `pending` return it; increment `attempts`; resolve `connection = session.get(NetworkConnection, row.network_connection_id)` if id else `None`; get adapter via `get_adapter(connection, chirpstack_client=self._chirpstack_client)`; call `adapter.send_downlink(row.dev_eui, bytes(row.payload), row.f_port, row.confirmed, connection)`.
  - `ProviderUnsupportedOperation`: `status="failed"`, set `last_error`, commit/refresh/return.
  - Other `Exception`: `last_error=str(exc)[:2000]`; if `attempts >= max_attempts` → `status="failed"`; else `status="pending"` and `scheduled_at = now + backoff(attempts)`; commit/refresh/return.
  - Success: `status="sent"`, `sent_at=now`, `last_error=None`; commit/refresh/return.
- `retry_pending`: select due ids (`status == "pending"`, `attempts < max_attempts`, `scheduled_at <= now`) ordered by `scheduled_at`, limit 100; for each id call `claim_downlink`, then `deliver`; count attempts; rollback on unexpected exception. Return count.
- `retry_once`: open session via `session_factory` and return `retry_pending(session)`.
- `run_forever`: loop `await asyncio.to_thread(self.retry_once)` then `asyncio.wait_for(stop_event.wait(), timeout=settings.downlink_worker_interval_seconds)`, logging exceptions like `RuleSyncService.run_forever`.

- [ ] **Step 4: Run worker tests**

Run: `poetry -C linx_core/services/control_api run pytest tests/test_downlink_worker.py -q`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add linx_core/services/control_api/src/control_api/downlink_worker.py \
  linx_core/services/control_api/tests/test_downlink_worker.py
git commit -m "feat(control-api): worker de retry da downlink_queue (#97)"
```

---

### Task 4: Ligar o worker no lifespan e usar o serviço na rota interna

**Files:**
- Modify: `linx_core/services/control_api/src/control_api/main.py`
- Modify: `linx_core/services/control_api/src/control_api/routes/internal.py`
- Modify: `linx_core/services/control_api/tests/conftest.py`
- Modify: `linx_core/services/control_api/tests/test_main.py`
- Modify: `linx_core/services/control_api/tests/test_external_downlinks.py`

**Interfaces:**
- Consumes: `DownlinkRetryWorker` do Task 3 e `DownlinkService` do Task 2.
- Produces: worker iniciado no `lifespan` quando `settings.downlink_worker_enabled` e rota `/internal/v1/.../downlinks` roteando por `DownlinkService`.

- [ ] **Step 1: Prepare test environment and write failing tests**

In `tests/conftest.py`, add `os.environ.setdefault("DOWNLINK_WORKER_ENABLED", "false")`
near `RULE_SYNC_WORKER_ENABLED`.

In `test_main.py`, add a lifespan test using a fake `DownlinkRetryWorker` that
records start/stop (same shape as `test_lifespan_starts_and_stops_container_monitor`),
monkeypatching `main_module.settings.downlink_worker_enabled = True` and
`main_module.get_chirpstack_client` to return a fake; assert `run_forever` was
called and the stop event was set when `TestClient(app)` exits.

In `test_external_downlinks.py`, add
`test_internal_downlink_provider_failure_returns_202_and_queues`:
set `external_context.chirpstack.enqueue_error = ExternalServiceError("chirpstack", "enqueue", "boom")`,
post to `/internal/v1/apps/{app_id}/devices/{DEV_EUI}/downlinks` with a valid
`downlinks:write` credential, assert `202 {"status": "queued"}` and query
`DownlinkQueue` (via `external_context.db.scalar(select(DownlinkQueue))`) for a
`pending` row with original payload bytes.

- [ ] **Step 2: Run tests to verify they fail**

Run: `poetry -C linx_core/services/control_api run pytest tests/test_main.py tests/test_external_downlinks.py -q`

Expected: FAIL — worker não é iniciado / rota interna ainda chama `chirpstack.enqueue` direto.

- [ ] **Step 3: Implement wiring and route reuse**

In `main.py`:
- import `get_chirpstack_client` from `control_api.dependencies` and `DownlinkRetryWorker` from `control_api.downlink_worker`;
- initialize `downlink_task = None`;
- after the rule sync task block add:

```python
if settings.downlink_worker_enabled:
    downlink_task = asyncio.create_task(
        DownlinkRetryWorker(
            chirpstack_client=get_chirpstack_client()
        ).run_forever(stop_event)
    )
```

- in `finally`, after awaiting/cancelling the existing `task`, do the same for `downlink_task` (timeout 5s, cancel if timeout). Keep `close_chirpstack_client()` in the final cleanup.

In `routes/internal.py`, import `DownlinkService` and replace the direct
`try: chirpstack.enqueue(...) except ExternalServiceError...` block in
`enqueue_app_downlink` with:

```python
return DownlinkService().enqueue(
    db,
    chirpstack,
    app_id,
    device.dev_eui,
    payload.decoded_payload(),
    payload.f_port,
    payload.confirmed,
)
```

- [ ] **Step 4: Run focused tests**

Run: `poetry -C linx_core/services/control_api run pytest tests/test_main.py tests/test_external_downlinks.py tests/test_downlinks.py tests/test_external_routes.py -q`

Expected: PASS. If the new lifespan test leaves the worker task pending, verify `DOWNLINK_WORKER_ENABLED=false` is set before `control_api.config` import in `conftest.py`.

- [ ] **Step 5: Commit**

```bash
git add linx_core/services/control_api/src/control_api/main.py \
  linx_core/services/control_api/src/control_api/routes/internal.py \
  linx_core/services/control_api/tests/conftest.py \
  linx_core/services/control_api/tests/test_main.py \
  linx_core/services/control_api/tests/test_external_downlinks.py
git commit -m "feat(control-api): inicia worker de downlinks e unifica rota interna (#108)"
```

---

### Task 5: Configuração de deploy e documentação

**Files:**
- Modify: `linx_core/docker-compose.yml`
- Modify: `linx_core/.env.example`
- Modify: `infra/kubernetes/base/control-api.yaml`
- Modify: `linx_core/services/control_api/README.md`

**Interfaces:**
- Consumes: variáveis de settings do Task 2.

- [ ] **Step 1: Add Compose/K8s env and document the behavior**

In `control_api` service of `linx_core/docker-compose.yml`, add:

```yaml
- DOWNLINK_WORKER_ENABLED=${DOWNLINK_WORKER_ENABLED:-true}
- DOWNLINK_WORKER_INTERVAL_SECONDS=${DOWNLINK_WORKER_INTERVAL_SECONDS:-30}
- DOWNLINK_MAX_ATTEMPTS=${DOWNLINK_MAX_ATTEMPTS:-3}
- DOWNLINK_BACKOFF_SECONDS=${DOWNLINK_BACKOFF_SECONDS:-2}
- DOWNLINK_BACKOFF_MAX_SECONDS=${DOWNLINK_BACKOFF_MAX_SECONDS:-30}
- DOWNLINK_CLAIM_TTL_SECONDS=${DOWNLINK_CLAIM_TTL_SECONDS:-30}
```

In `infra/kubernetes/base/control-api.yaml`, add an explicit
`DOWNLINK_WORKER_ENABLED` env value `"true"` (single replica) next to the
existing worker flags.

In `linx_core/.env.example`, add a comment block for downlinks with the six
variables and defaults copied from Global Constraints.

In `control_api/README.md`, add a “Retry de downlinks” section explaining:
immediate attempt in `DownlinkService`, fallback to `downlink_queue`, worker
with backoff, states `pending/sent/failed`, and the `DOWNLINK_*` env vars.
Add `DOWNLINK_*` to the configuration table.

- [ ] **Step 2: Run config tests and lint**

Run: `poetry -C linx_core/services/control_api run pytest tests/test_main.py tests/test_downlink_service.py tests/test_downlink_worker.py -q`

Run: `poetry -C linx_core/services/control_api run task lint-check`

Expected: tests PASS and formatting checks clean.

- [ ] **Step 3: Commit**

```bash
git add linx_core/docker-compose.yml \
  linx_core/.env.example \
  infra/kubernetes/base/control-api.yaml \
  linx_core/services/control_api/README.md
git commit -m "docs(control-api): documenta fila e worker de downlinks (#108)"
```

---

### Task 6: Verificação ponta a ponta (manual)

**Files:** none.

- [ ] **Step 1: Subir o stack local e validar o caminho feliz**

Com o ChirpStack, gateway bridge, control_api e frontend no ar, abrir a tela de
devices/aplications, usar “Enviar Comando”, enviar um payload JSON e confirmar
`202`/mensagem de sucesso no modal e o item enfileirado no ChirpStack
(`Devices → Events`/fila do device). Confirmar que o downlink chega ao gateway.

- [ ] **Step 2: Validar o fallback operacional**

Parar o container/serviço do ChirpStack, enviar outro comando pelo frontend e
confirmar:
- o modal mostra sucesso (`202`);
- existe uma linha em `downlink_queue` com `status='pending'`, `payload`
  contendo os bytes originais, `f_port` e `confirmed`.

- [ ] **Step 3: Validar o reprocessamento**

Subir o ChirpStack novamente, aguardar o ciclo do worker
(`DOWNLINK_WORKER_INTERVAL_SECONDS`, default 30s) e confirmar na tabela
`downlink_queue` o item com `status='sent'` e `sent_at` preenchido, e o
downlink enfileirado no ChirpStack. Confirmar que um erro permanente
(provider não suportado ou `max_attempts` esgotado) termina em `failed` com
`last_error`.
