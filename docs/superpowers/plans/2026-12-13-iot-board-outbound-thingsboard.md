# Integração de Saída para IoT Boards (MVP ThingsBoard) — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Enviar a telemetria já coletada pelo LINX para o ThingsBoard (Device HTTP API), por aplicação, com retry/idempotência e um contrato de adaptador extensível a outros boards.

**Architecture:** Modelos `board_integrations`/`board_deliveries` no Postgres principal, CRUD JWT no `control_api`, contrato `OutboundTelemetry` + `BoardAdapter` no `telemetry_edge`, worker drenando `linx.telemetry.boards.{app_id}` com cache de integrações e retry em ZSET Redis. `ThingsBoardAdapter` faz `POST /api/v1/{device_token}/telemetry` com token por `dev_eui` cifrado em repouso.

**Tech Stack:** Python 3.12, FastAPI, SQLAlchemy/Alembic, asyncpg, Redis, httpx, paho não usado no MVP.

**Spec:** `docs/superpowers/specs/2026-12-13-iot-board-outbound-thingsboard-design.md`

## Global Constraints

- Não alterar `client/frontend/...` nem arquivos não rastreados de outros agentes.
- Uma integração pertence a uma `application`; nenhum evento cruza `app_id`.
- Tokens do board cifrados com `LINX_ENCRYPTION_KEY` (`encrypt_secret`), nunca em log nem em resposta.
- `kind` sem CHECK no banco; validado no schema (`Literal["thingsboard"]`) e no registry.
- TB: Device HTTP API (`POST /api/v1/{token}/telemetry`); Gateway API é MQTT-only e fica fora do MVP.
- Backoff do board = `BACKOFF_SCHEDULE` de `webhook_delivery` (5,25,120,600,1800,3600,7200,14400 s), `MAX_ATTEMPTS = 8`.
- Commits em português, Conventional Commits, `git add` arquivo por arquivo.
- Rodar testes com `poetry -C <pacote> run pytest` a partir da raiz do repo.

## Review Focus

1. Evento cujo `payload` só tem strings/bool (`payload_raw` no caminho canônico) → nada é enviado nem registrado.
2. `dev_eui` sem token na integração → evento descartado com log, sem exceção e sem linha `board_deliveries`.
3. TB responde `500` e depois `200` → a mesma entrega termina `success` uma vez, sem duplicar ponto (mesmo `event_id`).
4. TB responde `401` → lote vira `dead`, sem retry infinito; corrigir o token não ressuscita eventos antigos.
5. Integração de outra app/desabilitada → nenhuma entrega, mesmo com evento na fila.

---

### Task 1: Modelos e migration

**Files:**
- Create: `linx_core/shared/src/linx_shared/models/board_integration.py`
- Create: `linx_core/shared/src/linx_shared/models/board_delivery.py`
- Modify: `linx_core/shared/src/linx_shared/models/__init__.py`
- Modify: `linx_core/shared/src/linx_shared/db/base.py`
- Create: `linx_core/services/identity_api/migrations/versions/a9b8c7d6e5f4_add_board_tables.py`
- Test: `linx_core/shared/tests/test_board_models.py`

**Interfaces:**
- Produces: `BoardIntegration` (`id`, `application_id`, `kind`, `enabled`, `config`, `credentials_encrypted`, `created_at`, `updated_at`), `BoardDelivery` (`id`, `integration_id`, `application_id`, `event_id`, `event_type`, `status`, `attempts`, `last_status_code`, `last_error`, `next_attempt_at`, `created_at`, `completed_at`).

- [ ] **Step 1: Write the failing test**

```python
# test_board_models.py — espelhar estilo de test_webhook_models.py
def test_board_integration_table_shape():
    t = BoardIntegration.__table__
    assert t.name == "board_integrations"
    assert {c.name for c in t.c} == {
        "id", "application_id", "kind", "enabled", "config",
        "credentials_encrypted", "created_at", "updated_at",
    }
    assert any(c.name == "application_id" for c in t.c)
    assert "uq_board_integrations_application_kind" in {
        c.name for c in t.constraints
    }

def test_board_delivery_unique_integration_event():
    t = BoardDelivery.__table__
    assert t.name == "board_deliveries"
    assert "uq_board_deliveries_integration_event" in {
        c.name for c in t.constraints
    }
    assert isinstance(t.c.integration_id.type, PGUUID)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `poetry -C linx_core/shared run pytest tests/test_board_models.py -q`
Expected: FAIL (`ImportError: BoardIntegration`).

- [ ] **Step 3: Implement the models and export them**

- `BoardIntegration`: copiar padrão de `WebhookEndpoint` para timestamps/FKs; `kind: String(32)`, `enabled: Boolean(default=True, server_default=true)`, `config: JSONB(default=dict)`, `credentials_encrypted: LargeBinary(nullable=True)`; `UniqueConstraint("application_id","kind", name="uq_board_integrations_application_kind")`; `Index("ix_board_integrations_application_enabled", application_id, enabled)`.
- `BoardDelivery`: copiar `WebhookDelivery` trocando `webhook_id` por `integration_id` (FK `board_integrations.id`, CASCADE) e adicionando `UniqueConstraint("integration_id","event_id", name="uq_board_deliveries_integration_event")`.
- Adicionar imports/`__all__` em `models/__init__.py` e imports `# noqa: F401` em `db/base.py`.
- Migration: `revision = "a9b8c7d6e5f4"`, `down_revision = "e7a1b2c3d4f5"` (head atual do identity_api); `op.create_table` espelhando os models, com `server_default` de `enabled`/`config`/`created_at` e os índices/unique; `downgrade` derruba `board_deliveries` antes de `board_integrations`.

- [ ] **Step 4: Run test to verify it passes**

Run: `poetry -C linx_core/shared run pytest tests/test_board_models.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add linx_core/shared/src/linx_shared/models/board_integration.py \
  linx_core/shared/src/linx_shared/models/board_delivery.py \
  linx_core/shared/src/linx_shared/models/__init__.py \
  linx_core/shared/src/linx_shared/db/base.py \
  linx_core/services/identity_api/migrations/versions/a9b8c7d6e5f4_add_board_tables.py \
  linx_core/shared/tests/test_board_models.py
git commit -m "feat(boards): modelos e migration de integrações de board IoT"
```

---

### Task 2: CRUD JWT no control_api

**Files:**
- Create: `linx_core/services/control_api/src/control_api/routes/board_integrations.py`
- Modify: `linx_core/services/control_api/src/control_api/main.py:56-57,218-219`
- Test: `linx_core/services/control_api/tests/test_board_integrations.py`

**Interfaces:**
- Consumes: `BoardIntegration`, `BoardDelivery` (Task 1); `require_access_token`, `ensure_tenant_access`; `encrypt_secret`, `load_secret_encryption_key`, `settings.linx_encryption_key`.
- Produces: rotas `POST/GET/PATCH/DELETE /api/v1/tenant/{tenant_id}/applications/{app_id}/board-integrations` e `GET .../{id}/deliveries`; schema `BoardIntegrationCreate(kind: Literal["thingsboard"], config: dict, credentials: BoardCredentials, enabled: bool = True)`, `BoardCredentials(device_tokens: dict[str, str] = {})`; resposta `BoardIntegrationResponse` com `has_credentials` e `device_euis: list[str]`.

- [ ] **Step 1: Write the failing test**

```python
# helpers locais: _tenant_app(db_session) e _headers(jwt_private_key, ...)
# copiados de tests/test_webhooks_jwt.py (admin=True para escrita).
def test_create_masks_tokens_and_lists_device_euis(db_session, jwt_private_key):
    tenant, application = _tenant_app(db_session)
    headers = _headers(jwt_private_key, tenant_id=tenant.id, admin=True)
    url = f"/api/v1/tenant/{tenant.id}/applications/{application.id}/board-integrations"

    resp = client.post(
        url, headers=headers,
        json={
            "kind": "thingsboard",
            "config": {"base_url": "https://tb.test", "mode": "device_token"},
            "credentials": {"device_tokens": {"aabbcc": "secret-token"}},
        },
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["has_credentials"] is True
    assert body["device_euis"] == ["aabbcc"]
    assert "secret-token" not in resp.text
    assert "secret-token" not in client.get(url, headers=headers).text

def test_create_rejects_unknown_kind(db_session, jwt_private_key):
    tenant, application = _tenant_app(db_session)
    resp = client.post(
        f"/api/v1/tenant/{tenant.id}/applications/{application.id}/board-integrations",
        headers=_headers(jwt_private_key, tenant_id=tenant.id, admin=True),
        json={"kind": "other", "config": {}},
    )
    assert resp.status_code == 422

def test_other_tenant_gets_404(db_session, jwt_private_key):
    _, application = _tenant_app(db_session)
    resp = client.get(
        f"/api/v1/tenant/{uuid4()}/applications/{application.id}/board-integrations",
        headers=_headers(jwt_private_key, tenant_id=None, admin=True),
    )
    assert resp.status_code == 404
```

- [ ] **Step 2: Run test to verify it fails**

Run: `poetry -C linx_core/services/control_api run pytest tests/test_board_integrations.py -q`
Expected: FAIL (404 rota inexistente).

- [ ] **Step 3: Implement the router**

- `POST`: valida tenant/app (`_require_tenant`/`_require_application` copiados de `webhooks_jwt.py`), chama `ensure_tenant_access(principal, tenant_id, write=True)`, cifra `{"device_tokens": ...}` com `encrypt_secret(json.dumps(...), load_secret_encryption_key(settings.linx_encryption_key))`, salva `credentials_encrypted=envelope.encode("utf-8")`; conflito `(application_id, kind)` → `409`.
- `GET` lista e `PATCH` (config/enabled/credentials opcionais; `credentials=None` preserva o blob); `DELETE` 204; `GET /{id}/deliveries` ordenado por `created_at desc` e filtrado por app.
- Resposta nunca lê `credentials_encrypted`; `has_credentials = bool(...)`; `device_euis = sorted(decrypt(...)["device_tokens"])` com falha de decrypt → `[]`.
- Registrar `board_integrations_router` no `main.py` após `webhooks_jwt_router`.

- [ ] **Step 4: Run test to verify it passes**

Run: `poetry -C linx_core/services/control_api run pytest tests/test_board_integrations.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add linx_core/services/control_api/src/control_api/routes/board_integrations.py \
  linx_core/services/control_api/src/control_api/main.py \
  linx_core/services/control_api/tests/test_board_integrations.py
git commit -m "feat(boards): CRUD de integrações de board por aplicação"
```

---

### Task 3: Contrato de saída

**Files:**
- Create: `linx_core/services/telemetry_edge/src/telemetry_edge/boards/__init__.py`
- Create: `linx_core/services/telemetry_edge/src/telemetry_edge/boards/contract.py`
- Test: `linx_core/services/telemetry_edge/tests/test_board_contract.py`

**Interfaces:**
- Produces: `OutboundTelemetry(app_id, device_name, event_type, timestamp_ms, values, rssi, snr, envelope_id)` e `build_outbound(item: TelemetryItem, *, device_name: str | None = None, send_radio: bool = True) -> OutboundTelemetry | None`.

- [ ] **Step 1: Write the failing test**

```python
def _item(payload, **kw):
    return TelemetryItem(
        dev_eui="aabbcc", event_type="up", payload=payload,
        timestamp=datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc),
        rssi=-98, snr=7.5, envelope_id="e-1", **kw,
    )

def test_keeps_only_numerics_and_adds_radio():
    out = build_outbound(_item({"temperature": 21.5, "humidity": 60,
                                "label": "x", "ok": True}))
    assert out.values == {"temperature": 21.5, "humidity": 60, "rssi": -98, "snr": 7.5}
    assert out.timestamp_ms == 1765633440000
    assert out.device_name == "aabbcc"

def test_returns_none_without_numeric_values():
    assert build_outbound(_item({"payload_raw": "AA==", "provider": "chirpstack"})) is None

def test_device_name_override():
    out = build_outbound(_item({"v": 1}), device_name="sensor-1")
    assert out.device_name == "sensor-1"

def test_send_radio_false_omits_rssi_snr():
    out = build_outbound(_item({"v": 1}), send_radio=False)
    assert out.values == {"v": 1}
```

- [ ] **Step 2: Run test to verify it fails**

Run: `poetry -C linx_core/services/telemetry_edge run pytest tests/test_board_contract.py -q`
Expected: FAIL (`ImportError`).

- [ ] **Step 3: Implement `contract.py`**

- `frozen dataclass` com os campos acima; `values: dict[str, float | int]`.
- `build_outbound`: copia entradas `isinstance(v, (int, float)) and not isinstance(v, bool)`; inclui `rssi`/`snr` quando não nulos e `send_radio`; `timestamp_ms = int(item.timestamp.timestamp() * 1000)`; retorna `None` se `values` vazio.

- [ ] **Step 4: Run test to verify it passes**

Run: `poetry -C linx_core/services/telemetry_edge run pytest tests/test_board_contract.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add linx_core/services/telemetry_edge/src/telemetry_edge/boards/__init__.py \
  linx_core/services/telemetry_edge/src/telemetry_edge/boards/contract.py \
  linx_core/services/telemetry_edge/tests/test_board_contract.py
git commit -m "feat(boards): contrato canônico de saída de telemetria"
```

---

### Task 4: `BoardAdapter` + `ThingsBoardAdapter`

**Files:**
- Create: `linx_core/services/telemetry_edge/src/telemetry_edge/boards/base.py`
- Create: `linx_core/services/telemetry_edge/src/telemetry_edge/boards/thingsboard.py`
- Create: `linx_core/services/telemetry_edge/src/telemetry_edge/boards/registry.py`
- Test: `linx_core/services/telemetry_edge/tests/test_board_thingsboard.py`

**Interfaces:**
- Consumes: `OutboundTelemetry` (Task 3).
- Produces: `BoardIntegrationRuntime(id, application_id, kind, config: dict, credentials: dict, enabled: bool)`; `BoardSendResult(outcome: Literal["success","retry","dead"], status_code: int | None = None, error: str | None = None)`; `BoardAdapter.send(runtime, items: list[OutboundTelemetry]) -> BoardSendResult`; `ThingsBoardAdapter(transport=None, timeout=10.0)`; `adapter_for(kind: str) -> BoardAdapter`.

- [ ] **Step 1: Write the failing test**

```python
def _runtime(device="aabbcc", token="tok"):
    return BoardIntegrationRuntime(
        id=uuid4(), application_id=uuid4(), kind="thingsboard",
        config={"base_url": "https://tb.test", "mode": "device_token"},
        credentials={"device_tokens": {device: token}}, enabled=True,
    )

def _out(device="aabbcc"):
    return OutboundTelemetry(
        app_id="app", device_name=device, event_type="up",
        timestamp_ms=1765633440000, values={"temperature": 21.5},
    )

async def test_posts_device_http_payload():
    seen = {}
    def handler(request):
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(200)
    adapter = ThingsBoardAdapter(transport=httpx.MockTransport(handler))
    result = await adapter.send(_runtime(), [_out()])
    assert result.outcome == "success"
    assert seen["url"] == "https://tb.test/api/v1/tok/telemetry"
    assert seen["body"] == [
        {"ts": 1765633440000, "values": {"temperature": 21.5}}
    ]

@pytest.mark.parametrize("status,outcome", [(401, "dead"), (404, "dead"),
                                            (429, "retry"), (500, "retry")])
async def test_maps_status_to_outcome(status, outcome):
    adapter = ThingsBoardAdapter(
        transport=httpx.MockTransport(lambda r: httpx.Response(status))
    )
    assert (await adapter.send(_runtime(), [_out()])).outcome == outcome

async def test_unmapped_device_is_dead_without_request():
    adapter = ThingsBoardAdapter(
        transport=httpx.MockTransport(lambda r: httpx.Response(200))
    )
    result = await adapter.send(_runtime(device="other"), [_out()])
    assert result.outcome == "dead"
    assert result.error == "device_unmapped"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `poetry -C linx_core/services/telemetry_edge run pytest tests/test_board_thingsboard.py -q`
Expected: FAIL (`ImportError`).

- [ ] **Step 3: Implement the adapter and registry**

- `base.py`: dataclasses + `Protocol` acima.
- `thingsboard.py`: `AsyncClient(transport=transport, timeout=timeout)`; resolve token em `credentials["device_tokens"][items[0].device_name]` (ausente → `dead/device_unmapped`); corpo `[{"ts": item.timestamp_ms, "values": item.values}]`; `2xx → success`; `401/403/404 → dead`; `429` e `>=500 → retry`; exceção de rede → `retry`; erro truncado em 512 chars, nunca inclui URL com token; `close()` fecha o client.
- `registry.py`: `_ADAPTERS = {"thingsboard": ThingsBoardAdapter()}`, `adapter_for` levanta `ValueError` para kind desconhecido.

- [ ] **Step 4: Run test to verify it passes**

Run: `poetry -C linx_core/services/telemetry_edge run pytest tests/test_board_thingsboard.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add linx_core/services/telemetry_edge/src/telemetry_edge/boards/base.py \
  linx_core/services/telemetry_edge/src/telemetry_edge/boards/thingsboard.py \
  linx_core/services/telemetry_edge/src/telemetry_edge/boards/registry.py \
  linx_core/services/telemetry_edge/tests/test_board_thingsboard.py
git commit -m "feat(boards): adaptador ThingsBoard via Device HTTP API"
```

---

### Task 5: Persistência de entregas e retry

**Files:**
- Create: `linx_core/services/telemetry_edge/src/telemetry_edge/board_repository.py`
- Create: `linx_core/services/telemetry_edge/src/telemetry_edge/board_delivery.py`
- Create: `linx_core/services/telemetry_edge/src/telemetry_edge/board_retry.py`
- Test: `linx_core/services/telemetry_edge/tests/test_board_delivery.py`

**Interfaces:**
- Consumes: `BoardIntegrationRuntime`, `BoardSendResult` (Task 4); `BACKOFF_SCHEDULE`, `MAX_ATTEMPTS`, `utcnow` de `webhook_delivery`.
- Produces: `BoardDeliveryRecord`; `BoardDeliveryRepository` Protocol (`list_enabled`, `get`, `find`, `save`); `SqlAlchemyBoardRepository(database_url)`; `BoardDeliveryService(repository, *, backoff=BACKOFF_SCHEDULE, max_attempts=MAX_ATTEMPTS, now_factory=utcnow)` com `.begin(integration_id, application_id, event_id, event_type) -> BoardDeliveryRecord` e `.finish(record, result) -> BoardDeliveryRecord`; `BoardRetryEntry(integration_id, application_id, device_name, events: list[dict], next_attempt_at, attempts=0)`; `RedisBoardRetryQueue(client).schedule(entry)` / `.drain_due(limit) -> list[BoardRetryEntry]` / `@classmethod from_json(raw) -> BoardRetryEntry`.

- [ ] **Step 1: Write the failing test**

```python
class FakeRepo:
    def __init__(self): self.records = {}
    async def find(self, integration_id, event_id):
        return self.records.get((integration_id, event_id))
    async def save(self, record):
        self.records[(record.integration_id, record.event_id)] = record
        return record

async def test_retry_sets_backoff_and_increments_attempts():
    repo = FakeRepo()
    service = BoardDeliveryService(repo, now_factory=lambda: NOW)
    rec = await service.begin(uuid4(), uuid4(), uuid4(), "up")
    failed = await service.finish(rec, BoardSendResult("retry", 500, "HTTP 500"))
    assert failed.status == "failed"
    assert failed.attempts == 1
    assert failed.next_attempt_at == NOW + timedelta(seconds=5)

async def test_dead_is_terminal():
    repo = FakeRepo(); service = BoardDeliveryService(repo, now_factory=lambda: NOW)
    rec = await service.begin(uuid4(), uuid4(), uuid4(), "up")
    dead = await service.finish(rec, BoardSendResult("dead", 401, "HTTP 401"))
    again = await service.finish(dead, BoardSendResult("retry", 500, "x"))
    assert again.status == "dead" and again.attempts == 1

async def test_max_attempts_becomes_dead():
    repo = FakeRepo()
    service = BoardDeliveryService(repo, max_attempts=2, now_factory=lambda: NOW)
    rec = await service.begin(uuid4(), uuid4(), uuid4(), "up")
    rec = await service.finish(rec, BoardSendResult("retry", 500, "x"))
    rec = await service.finish(rec, BoardSendResult("retry", 500, "x"))
    assert rec.status == "dead"

def test_retry_entry_roundtrip():
    entry = BoardRetryEntry(uuid4(), uuid4(), "aabbcc", [{"dev_eui": "aabbcc"}], NOW)
    assert RedisBoardRetryQueue.from_json(entry.to_json()) == entry
```

- [ ] **Step 2: Run test to verify it fails**

Run: `poetry -C linx_core/services/telemetry_edge run pytest tests/test_board_delivery.py -q`
Expected: FAIL (`ImportError`).

- [ ] **Step 3: Implement repository, delivery and retry**

- `board_repository.py`: espelhar `SqlAlchemyWebhookRepository` (`connect/close/_require_sessions`); `list_enabled` filtra `enabled is True`; `credentials` já decifrado em `to_runtime(row)` usando `load_secret_encryption_key(settings.linx_encryption_key)` e `decrypt_secret`; decrypt falha → `{"device_tokens": {}}` + log.
- `board_delivery.py`: `BoardDeliveryRecord` dataclass com os campos de `BoardDelivery`; `begin` devolve existente (inclusive `success`/`dead`) ou cria `pending`; `finish` incrementa `attempts`, aplica sucesso/falha, backoff `BACKOFF_SCHEDULE[min(attempts-1, len-1)]`, e vira `dead` em `attempts >= max_attempts`; registros `success`/`dead` retornam intactos.
- `board_retry.py`: ZSET `linx.telemetry.board.retries`, score = epoch; `schedule` = `ZADD`; `drain_due` = `ZRANGEBYSCORE -inf now LIMIT 0 n` seguido de `ZREM` por membro (processamento único), parse JSON com `from_json`.
- Tipos: score/entrada serializável por `dataclasses.asdict`, UUIDs em `str`.

- [ ] **Step 4: Run test to verify it passes**

Run: `poetry -C linx_core/services/telemetry_edge run pytest tests/test_board_delivery.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add linx_core/services/telemetry_edge/src/telemetry_edge/board_repository.py \
  linx_core/services/telemetry_edge/src/telemetry_edge/board_delivery.py \
  linx_core/services/telemetry_edge/src/telemetry_edge/board_retry.py \
  linx_core/services/telemetry_edge/tests/test_board_delivery.py
git commit -m "feat(boards): entregas idempotentes e retry de boards"
```

---

### Task 6: Dispatcher, cache e worker

**Files:**
- Create: `linx_core/services/telemetry_edge/src/telemetry_edge/board_dispatch.py`
- Modify: `linx_core/services/telemetry_edge/src/telemetry_edge/fanout.py:27-35,78-88,123-128`
- Test: `linx_core/services/telemetry_edge/tests/test_board_dispatch.py`
- Test: `linx_core/services/telemetry_edge/tests/test_fanout.py`

**Interfaces:**
- Consumes: tudo das Tasks 3–5; `event_identity` de `webhook_dispatch`.
- Produces: `board_queue(app_id) -> str` (`linx.telemetry.boards.{app_id}`); `Fanout.dequeue_board(app_id)`; `IntegrationCache(repository, ttl_seconds=30).enabled(app_id) -> list[BoardIntegrationRuntime]`; `BoardDispatcher(cache, adapters, deliveries, retry_queue).dispatch(app_id, event) -> int`; `BoardDispatcher.redeliver(entry) -> int`; `BoardWorker(fanout, dispatcher, batch_size=50, poll_interval=1.0).run_once() -> int` / `.run(stop_event=None)`.
- Retry payload: cada item de `BoardRetryEntry.events` é `{"event_id": "<uuid>", "outbound": <OutboundTelemetry.asdict()>}`; `redeliver` reconstrói `OutboundTelemetry(**item["outbound"])` e finaliza os mesmos registros.

- [ ] **Step 1: Write the failing test**

```python
class FakeAdapter:
    kind = "thingsboard"
    def __init__(self, result=None): self.calls = []; self.result = result or BoardSendResult("success", 200)
    async def send(self, runtime, items): self.calls.append((runtime.id, items)); return self.result

async def test_dispatches_numeric_event_to_enabled_integration():
    adapter = FakeAdapter(); dispatcher = _dispatcher(adapter)
    sent = await dispatcher.dispatch(APP, _event({"temperature": 21.5}))
    assert sent == 1
    assert adapter.calls[0][1][0].values["temperature"] == 21.5

async def test_skips_string_only_payload():
    adapter = FakeAdapter(); dispatcher = _dispatcher(adapter)
    assert await dispatcher.dispatch(APP, _event({"payload_raw": "AA=="})) == 0
    assert adapter.calls == []

async def test_skips_unmapped_device():
    adapter = FakeAdapter(); dispatcher = _dispatcher(adapter, device_tokens={})
    assert await dispatcher.dispatch(APP, _event({"v": 1})) == 0
    assert adapter.calls == []

async def test_other_app_never_receives():
    adapter = FakeAdapter(); dispatcher = _dispatcher(adapter)
    assert await dispatcher.dispatch(uuid4(), _event({"v": 1})) == 0

async def test_retry_schedules_single_entry_for_batch():
    adapter = FakeAdapter(BoardSendResult("retry", 500, "x"))
    queue = FakeRetryQueue(); dispatcher = _dispatcher(adapter, queue=queue)
    await dispatcher.dispatch(APP, _event({"v": 1}))
    assert len(queue.scheduled) == 1
    assert len(queue.scheduled[0].events) == 1

async def test_redeliver_success_marks_records():
    adapter = FakeAdapter(); dispatcher = _dispatcher(adapter)
    outbound = {
        "app_id": str(APP), "device_name": "aabbcc", "event_type": "up",
        "timestamp_ms": 1, "values": {"v": 2}, "rssi": None, "snr": None,
        "envelope_id": None,
    }
    entry = BoardRetryEntry(
        INTEGRATION, APP, "aabbcc",
        [{"event_id": str(uuid4()), "outbound": outbound}], NOW,
    )
    assert await dispatcher.redeliver(entry) == 1
```

Helpers `_event`, `_dispatcher`, `FakeRepo`, `FakeRetryQueue` no arquivo de teste; `_dispatcher` injeta cache fake com uma `BoardIntegrationRuntime` para `APP`.

- [ ] **Step 2: Run test to verify it fails**

Run: `poetry -C linx_core/services/telemetry_edge run pytest tests/test_board_dispatch.py -q`
Expected: FAIL (`ImportError`).

- [ ] **Step 3: Implement dispatch and fanout enqueue**

- `fanout.py`: `_BOARD_PREFIX = "linx.telemetry.boards"`; `board_queue`; `publish` faz `RPUSH board_queue(app_id)` depois do webhook; `dequeue_board` = `LPOP`+`json.loads`.
- `board_dispatch.py`:
  - `IntegrationCache.enabled`: TTL por app, chama `repository.list_enabled` só no miss; devolve runtimes com `enabled`.
  - `BoardDispatcher.dispatch`: valida UUID; `event_type`; `integrations = await cache.enabled(app_id)`; para cada integração com `"*"`/evento aceito (config `events` default `["up"]`), `build_outbound(item, device_name=config.get("device_map",{}).get(dev_eui), send_radio=config.get("send_radio", True))`; `None` → log `board.event_skipped` e segue; token ausente → log `board.device_unmapped` e segue sem criar linha; cria/abre `BoardDeliveryService.begin` para cada evento, agrupa por device, chama `adapter_for(kind).send`, aplica `finish` em cada e, para lote `retry`, agenda `BoardRetryEntry(..., events=[{"event_id": str(event_id), "outbound": asdict(outbound)}, ...])`; falha de uma integração não interrompe as demais.
  - `redeliver(entry)`: reconstrói `OutboundTelemetry(**item["outbound"])` a partir de `entry.events`, garante os registros via `begin(integration_id, application_id, UUID(item["event_id"]), event_type)` e reusa o mesmo caminho de envio/finalização.
  - `BoardWorker.run_once`: `SCAN linx.telemetry.boards.*`, `LPOP` até `batch_size` por fila, chama `dispatch`; `run` com pausa e isolamento por `try/except`, parável por `asyncio.Event`.
- Atualizar `test_fanout.py`: novo `test_board_enqueue_isolated_by_app` (publica em A, `dequeue_board(A)` não nulo, `dequeue_board(B)` nulo).

- [ ] **Step 4: Run tests to verify they pass**

Run: `poetry -C linx_core/services/telemetry_edge run pytest tests/test_board_dispatch.py tests/test_fanout.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add linx_core/services/telemetry_edge/src/telemetry_edge/board_dispatch.py \
  linx_core/services/telemetry_edge/src/telemetry_edge/fanout.py \
  linx_core/services/telemetry_edge/tests/test_board_dispatch.py \
  linx_core/services/telemetry_edge/tests/test_fanout.py
git commit -m "feat(boards): worker de dispatch e enfileiramento por aplicação"
```

---

### Task 7: Settings, retry executor e wiring no lifespan

**Files:**
- Modify: `linx_core/services/telemetry_edge/src/telemetry_edge/config.py:66-100`
- Modify: `linx_core/services/telemetry_edge/src/telemetry_edge/main.py:44-155`
- Test: `linx_core/services/telemetry_edge/tests/test_board_wiring.py`

**Interfaces:**
- Consumes: Tasks 5–6.
- Produces: settings `board_worker_poll_seconds`, `board_worker_batch_size`, `board_retry_poll_seconds`, `board_retry_batch_size`, `board_http_timeout_seconds`, `board_cache_ttl_seconds`; `BoardRetryExecutor(queue, dispatcher, batch_size, poll_interval).run_once()` / `.run(stop_event=None)`; `app.state.board_worker`/`app.state.board_retry_executor`.

- [ ] **Step 1: Write the failing test**

```python
async def test_retry_executor_redelivers_due_entry():
    queue = FakeRetryQueue(entries=[entry()])
    dispatcher = FakeDispatcher(results=[1])
    executor = BoardRetryExecutor(queue, dispatcher, batch_size=10)
    assert await executor.run_once() == 1
    assert dispatcher.entries == [queue.entries[0]]

async def test_executor_isolates_failures():
    queue = FakeRetryQueue(entries=[entry(), entry()])
    dispatcher = FakeDispatcher(error_on_first=True)
    assert await executor.run_once() == 1
```

- [ ] **Step 2: Run test to verify it fails**

Run: `poetry -C linx_core/services/telemetry_edge run pytest tests/test_board_wiring.py -q`
Expected: FAIL (`ImportError`).

- [ ] **Step 3: Implement settings, executor and lifespan wiring**

- `config.py`: campos com defaults (`1.0`, `50`, `1.0`, `50`, `10.0`, `30.0`).
- `BoardRetryExecutor` em `board_dispatch.py` (mesmo arquivo do worker, para manter coeso): `run_once` drena due e chama `redeliver`, isolando cada entrada; `run` loop com pausa, `stop_event`.
- `main.py`: após `webhook_repository.connect()`, criar `board_repository = SqlAlchemyBoardRepository(settings.webhook_db_url)`, `await connect`, `delivery_service = BoardDeliveryService(board_repository)`, `retry_queue = RedisBoardRetryQueue(fanout.client)`, `cache = IntegrationCache(board_repository, settings.board_cache_ttl_seconds)`, `dispatcher = BoardDispatcher(cache, adapters, delivery_service, retry_queue)`, `worker` e `executor`; criar tasks `telemetry-edge-boards` e `telemetry-edge-board-retries`; expor em `app.state`; no `finally`, cancelar/gather, `await delivery_service`/adapter clients `close()` e `await board_repository.close()`.

- [ ] **Step 4: Run test to verify it passes**

Run: `poetry -C linx_core/services/telemetry_edge run pytest tests/test_board_wiring.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add linx_core/services/telemetry_edge/src/telemetry_edge/config.py \
  linx_core/services/telemetry_edge/src/telemetry_edge/main.py \
  linx_core/services/telemetry_edge/src/telemetry_edge/board_dispatch.py \
  linx_core/services/telemetry_edge/tests/test_board_wiring.py
git commit -m "feat(boards): configuração e workers de boards no telemetry-edge"
```

---

### Task 8: Ambiente local e runbook da demo

**Files:**
- Modify: `infra/docker-compose.base.yml` (novo serviço + volume)
- Modify: `scripts/dev-stack.sh:24-30,665-683,687-712`
- Modify: `docs/superpowers/specs/2026-12-13-iot-board-outbound-thingsboard-design.md` (§8 já atualizado; ajustar se necessário)
- Test: verificação manual documentada abaixo

**Interfaces:**
- Produces: serviço `timescaledb-central` na rede `linx-network`; `dev-up` sobe `telemetry_edge` junto do core; runbook de demo em `docs/` (adicionar seção "Demo ThingsBoard" ao README de dev ou ao spec).

- [ ] **Step 1: Verificar o estado atual (falha esperada)**

Run: `docker compose -f infra/docker-compose.base.yml config --services | grep timescaledb-central`
Expected: sem saída (serviço inexistente).

- [ ] **Step 2: Adicionar `timescaledb-central` ao base**

Serviço: `image: timescale/timescaledb:2.13.1-pg14`, `restart: unless-stopped`, `env_file: .env`, `POSTGRES_USER/PASSWORD/DB` (`${POSTGRES_DB:-linx}` como user? usar `${POSTGRES_USER:-linx}`/`${POSTGRES_PASSWORD:?...}`/`TELEMETRY_STORE_DB:-telemetry`), volume `centralsqldata`, `networks: [linx-network]`, healthcheck `pg_isready -U ... -d ...`.

- [ ] **Step 3: Ajustar `dev-stack.sh`**

- Subir também o central: `compose_base up -d --wait ... rabbitmq timescaledb-central`.
- Remover `telemetry_edge` do `rm -sf` e incluí-lo no `compose_core up -d --build ...` (manter `integration_edge` fora).
- Atualizar os comentários/limitações (linhas 24-30 e 708-710) e a lista de serviços do `status`/`logs`.
- Adicionar `check telemetry_edge "http://127.0.0.1:8013/healthz"` ao `dev_smoke` opcionalmente.

- [ ] **Step 4: Rodar a stack e validar a demo**

```bash
make dev-up
docker ps --format '{{.Names}}' | grep -E 'timescaledb-central|telemetry_edge'
curl -s http://127.0.0.1:8013/healthz
# ThingsBoard local (opcional):
docker run -d --name tb -p 9090:9090 thingsboard/tb-postgres
# JWT admin:
TOKEN=$(curl -s -X POST http://127.0.0.1:8000/api/v1/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"email":"admin@linx.dev","password":"admin12345"}' | jq -r .token)
# Integração (IDs do tenant/app criados na UI):
curl -s -X POST "http://127.0.0.1:8000/api/v1/tenant/$TENANT_ID/applications/$APP_ID/board-integrations" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"kind":"thingsboard","config":{"base_url":"http://localhost:9090","mode":"device_token"},"credentials":{"device_tokens":{"<dev_eui>":"<tb-token>"}}}'
scripts/dev-stack.sh simulate <dev_eui> "$APP_ID"
curl -s "http://127.0.0.1:8000/api/v1/tenant/$TENANT_ID/applications/$APP_ID/board-integrations/$INTEGRATION_ID/deliveries" \
  -H "Authorization: Bearer $TOKEN" | jq '.[0].status'
```

Expected: `success` na entrega e o valor aparece em Latest telemetry do device no TB.

- [ ] **Step 5: Commit**

```bash
git add infra/docker-compose.base.yml scripts/dev-stack.sh \
  docs/superpowers/specs/2026-12-13-iot-board-outbound-thingsboard-design.md
git commit -m "chore(dev): subir timescaledb-central e telemetry-edge no ambiente local"
```

---

## Self-Review Notes

- Cobertura do spec: contrato (T3), adapter (T4), persistência (T1/T5), worker/fila (T6), config/lifespan (T7), CRUD (T2), ambiente/demo (T8).
- Sem tarefa para Kubernetes, `integration_edge` ou gateway MQTT: fora de escopo explícito (§10.1 do spec).
- Nomes usados de forma consistente: `BoardIntegrationRuntime`, `BoardSendResult`, `BoardDeliveryService.begin/finish`, `BoardRetryEntry`, `board_queue`, `IntegrationCache.enabled`, `BoardDispatcher.dispatch/redeliver`.
