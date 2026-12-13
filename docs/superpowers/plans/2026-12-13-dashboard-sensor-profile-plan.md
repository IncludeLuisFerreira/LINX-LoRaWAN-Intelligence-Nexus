# Dashboard adaptativo por perfil de sensor — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Dashboard renderiza widgets (`gauge`/`number`/`line`) por campo, adaptando-se ao perfil semântico do sensor declarado no backend.

**Architecture:** `telemetry_field` (tabela nova, FK em `devices`) guarda o perfil por campo; `Device.sensor_type` é só o preset inicial aplicado no provisionamento. O `control_api` entrega devices + `telemetry_fields`; a telemetria continua vindo do `telemetry_edge`. O merge perfil × série acontece no frontend.

**Tech Stack:** Python/FastAPI + SQLAlchemy 2 (modelos `Mapped`), Alembic (cadeia `identity_api`), React 19 + TypeScript + Recharts + Tailwind, vitest + RTL + MSW.

**Spec:** `docs/superpowers/specs/2026-12-13-dashboard-sensor-profile-design.md`

## Global Constraints

- Nomes de campo reais do payload são `temperature`, `humidity`, `battery`, `pressure` (não `temp`/`hum`) — casam com o mock de telemetria existente em `client/frontend/src/mocks/handlers.ts` e com os templates/heurísticas. O spec usava nomes ilustrativos; este plano fixa os reais.
- `Device.__tablename__` é `"devices"` (plural); FK de `telemetry_field.device_id` aponta para `devices.id`.
- Migrations de device vivem na cadeia `identity_api/migrations` (head atual = `0fa107dc14e4`). A cadeia `control_api` (tabela `alembic_version_control_api`) é dona de `rule`/`alert` — não usar para `telemetry_field`.
- Backend testa com `pytest` (Postgres em `localhost:55432`; conftest usa `Base.metadata.create_all`, não Alembic). Frontend testa com `npm run test` e `npm run lint` em `client/frontend/`.
- Convenção: `git add` explícito por arquivo; commits Conventional Commits em português, referenciando a issue (criar a issue antes do primeiro commit; usar `(#<issue>)`).
- Trabalhar em `git worktree` isolado a partir de `origin/develop` atualizada.

## Review Focus

Estes cinco insumos/falhas o spec implica mas nenhuma task testa por padrão — cada um ganha o teste que o prende na task dona, no estilo de step da própria task.

1. **Valor não numérico em campo mapeado** (ex.: `{"temperature": "n/a"}`): o widget `gauge`/`number` não deve crashar; campo não renderiza na v1. → teste na Task 9.
2. **Payload aninhado** (ex.: `{"env": {"temperature": 21}}`): chave-objeto é ignorada, `temperature` interno não resolvido, nada quebra. → teste na Task 10.
3. **`sensor_type` inválido no provisionamento**: `DeviceService.provision` deve rejeitar (400) sem criar linhas parciais nem o device. → teste na Task 5.
4. **Gauge sem `min`/`max` declarado e sem unidade conhecida**: deve derivar escala dos dados, nunca renderizar `0..100` fixo para °C. → teste na Task 9.
5. **"Todos os devices" com devices de tipos mistos**: mantém dropdown de métrica + linha multi-série, sem gauges por device (não quebra ao misturar perfis). → teste na Task 10.

---

### Task 1: Model `TelemetryField` + `Device.sensor_type` + relação

**Files:**
- Create: `linx_core/shared/src/linx_shared/models/telemetry_field.py`
- Modify: `linx_core/shared/src/linx_shared/models/device.py`
- Modify: `linx_core/shared/src/linx_shared/models/__init__.py`
- Test: `linx_core/services/control_api/tests/test_telemetry_field_model.py`

**Interfaces:**
- Produces: `TelemetryField` (tabela `telemetry_field`, colunas `id`, `device_id`, `field_name`, `label`, `unit`, `chart_type`, `aggregation`, `min_value`, `max_value`, `sort_order`); `Device.sensor_type: Mapped[str | None]`; `Device.telemetry_fields: Mapped[list["TelemetryField"]]` com `cascade="all, delete-orphan"` e `order_by="TelemetryField.sort_order"`.

- [ ] **Step 1: Escrever o teste que falha**

```python
# test_telemetry_field_model.py
from sqlalchemy.exc import IntegrityError
from linx_shared.models.device import Device
from linx_shared.models.telemetry_field import TelemetryField


def test_telemetry_field_defaults_and_constraints(db_session):
    device = Device(
        dev_eui="aabbccddeeff0011",
        app_id=None,  # FK sem alvo para teste de coluna; ver nota abaixo
        join_eui="0011223344556677",
        app_key=b"x",
        device_profile_id=__import__("uuid").uuid4(),
    )
    db_session.add(device)
    db_session.flush()

    field = TelemetryField(device_id=device.id, field_name="temperature")
    db_session.add(field)
    db_session.flush()

    assert field.id is not None
    assert field.chart_type == "line"
    assert field.aggregation == "none"
    assert field.min_value is None
    assert field.sort_order == 0


def test_telemetry_field_unique_per_device(db_session):
    device = Device(
        dev_eui="aabbccddeeff0011", join_eui="0011223344556677",
        app_key=b"x", device_profile_id=__import__("uuid").uuid4(),
    )
    db_session.add(device)
    db_session.flush()
    db_session.add(TelemetryField(device_id=device.id, field_name="temperature"))
    db_session.add(TelemetryField(device_id=device.id, field_name="temperature"))
    import pytest
    with pytest.raises(IntegrityError):
        db_session.flush()


def test_device_sensor_type_defaults_null(db_session):
    device = Device(
        dev_eui="aabbccddeeff0011", join_eui="0011223344556677",
        app_key=b"x", device_profile_id=__import__("uuid").uuid4(),
    )
    db_session.add(device)
    db_session.flush()
    assert device.sensor_type is None
    assert device.telemetry_fields == []
```

Nota: `Device.app_id` é NOT NULL com FK para `application.id`; o teste de coluna de `telemetry_field` não precisa de app real — usar `app_id=None` só funciona se o driver não validar a FK na flush em todos os casos. Se o flush falhar por `app_id` NOT NULL, criar `Application` + `Tenant` mínimos (padrão de `external_context` no conftest) em vez de `app_id=None`. Ajustar o fixture no Step 1 se necessário, mantendo as mesmas assertions.

- [ ] **Step 2: Rodar para ver falhar**

Run: `pytest linx_core/services/control_api/tests/test_telemetry_field_model.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'linx_shared.models.telemetry_field'`.

- [ ] **Step 3: Implementar `TelemetryField` em `linx_shared/models/telemetry_field.py`**

Colunas exatas: `id` UUID PK default `uuid.uuid4`; `device_id` UUID FK `devices.id ON DELETE CASCADE` index not null; `field_name String(100)` not null; `label String(100)` null; `unit String(20)` null; `chart_type String(20)` not null default `"line"` server_default `"line"`; `aggregation String(20)` not null default `"none"` server_default `"none"`; `min_value Float` null; `max_value Float` null; `sort_order Integer` not null default `0` server_default `"0"`. `__table_args__`: `UniqueConstraint("device_id", "field_name", name="uq_telemetry_field_device_field")`, `CheckConstraint("chart_type IN ('line','gauge','number')", name="ck_telemetry_field_chart_type")`, `CheckConstraint("aggregation IN ('none','avg','sum')", name="ck_telemetry_field_aggregation")`.

- [ ] **Step 4: Adicionar a `Device` em `linx_shared/models/device.py`**

Adicionar `sensor_type: Mapped[str | None] = mapped_column(String(50), nullable=True)` e `telemetry_fields: Mapped[list["TelemetryField"]] = relationship("TelemetryField", cascade="all, delete-orphan", order_by="TelemetryField.sort_order")` (com o import do `relationship` e a string de referência; registrar `TelemetryField` no `__init__.py` de `linx_shared.models` e em `__all__`).

- [ ] **Step 5: Rodar para ver passar**

Run: `pytest linx_core/services/control_api/tests/test_telemetry_field_model.py -v`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add linx_core/shared/src/linx_shared/models/telemetry_field.py \
        linx_core/shared/src/linx_shared/models/device.py \
        linx_core/shared/src/linx_shared/models/__init__.py \
        linx_core/services/control_api/tests/test_telemetry_field_model.py
git commit -m "feat(backend): adiciona modelo TelemetryField e sensor_type em Device (#<issue>)"
```

---

### Task 2: Migration `sensor_type` + `telemetry_field`

**Files:**
- Create: `linx_core/services/identity_api/migrations/versions/<rev>_add_sensor_type_and_telemetry_field.py`

**Interfaces:**
- Consumes: nomes de tabela/coluna da Task 1.
- Produces: migration com `down_revision = "0fa107dc14e4"` que aplica em Postgres limpo.

- [ ] **Step 1: Gerar a revisão**

Run: comando Alembic da cadeia `identity_api` (mesmo usado para `add_nickname_to_devices`) com mensagem `add sensor_type and telemetry_field`. Setar `down_revision = "0fa107dc14e4"` no arquivo gerado.

- [ ] **Step 2: Escrever `upgrade()`/`downgrade()`**

`upgrade`: `op.add_column("devices", sa.Column("sensor_type", sa.String(length=50), nullable=True))`; `op.create_table("telemetry_field", ...)` com colunas da Task 1 (`sa.Column("id", sa.UUID(), ...)`, `sa.Column("device_id", sa.UUID(), sa.ForeignKey("devices.id", ondelete="CASCADE"), nullable=False)`, `sa.Column("field_name", sa.String(length=100), nullable=False)`, `sa.Column("label", sa.String(length=100), nullable=True)`, `sa.Column("unit", sa.String(length=20), nullable=True)`, `sa.Column("chart_type", sa.String(length=20), nullable=False, server_default="line")`, `sa.Column("aggregation", sa.String(length=20), nullable=False, server_default="none")`, `sa.Column("min_value", sa.Float(), nullable=True)`, `sa.Column("max_value", sa.Float(), nullable=True)`, `sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0")`), `sa.UniqueConstraint("device_id", "field_name", name="uq_telemetry_field_device_field")`, `sa.CheckConstraint(...)` das duas checks, e `sa.Index` em `device_id`. `downgrade`: `op.drop_table("telemetry_field")` + `op.drop_column("devices", "sensor_type")`.

- [ ] **Step 3: Provar em Postgres limpo**

Run: `alembic upgrade head` (cadeia identity_api) contra `localhost:55432` limpo; depois `alembic downgrade -1` e `upgrade head` de novo.
Expected: sem erro; `\d telemetry_field` mostra as 10 colunas + índice + constraints.

- [ ] **Step 4: Commit**

```bash
git add linx_core/services/identity_api/migrations/versions/<rev>_add_sensor_type_and_telemetry_field.py
git commit -m "feat(backend): migration sensor_type e tabela telemetry_field (#<issue>)"
```

---

### Task 3: Catálogo de tipos `sensor_types.py`

**Files:**
- Create: `linx_core/services/control_api/src/control_api/sensor_types.py`
- Test: `linx_core/services/control_api/tests/test_sensor_types.py`

**Interfaces:**
- Produces: `FieldDef` (dataclass: `field_name: str`, `label: str | None = None`, `unit: str | None = None`, `chart_type: str = "line"`, `aggregation: str = "none"`, `min: float | None = None`, `max: float | None = None`, `sort_order: int = 0`); `SensorTypeTemplate` (dataclass: `label: str`, `fields: list[FieldDef]`); `SENSOR_TYPE_TEMPLATES: dict[str, SensorTypeTemplate]`; `resolve_sensor_type(sensor_type: str) -> SensorTypeTemplate | None`; `sensor_type_catalog() -> list[dict]` (cada dict: `{"id", "label", "fields": [{"field_name","label","unit","chart_type","aggregation","min","max"}]}`).

- [ ] **Step 1: Escrever o teste que falha**

```python
# test_sensor_types.py
from control_api.sensor_types import SENSOR_TYPE_TEMPLATES, resolve_sensor_type


def test_catalog_has_expected_types():
    assert set(SENSOR_TYPE_TEMPLATES) == {"temperature", "humidity", "weather", "generic"}
    temp = SENSOR_TYPE_TEMPLATES["temperature"]
    assert temp.label == "Temperatura"
    assert [f.field_name for f in temp.fields] == ["temperature", "battery"]
    gauge = temp.fields[0]
    assert gauge.chart_type == "gauge"
    assert gauge.unit == "°C"
    assert gauge.min == -20.0 and gauge.max == 60.0


def test_resolve_unknown_returns_none():
    assert resolve_sensor_type("nope") is None
    assert resolve_sensor_type("temperature").label == "Temperatura"
```

- [ ] **Step 2: Rodar para ver falhar** — Run: `pytest .../test_sensor_types.py -v`; Expected: FAIL (módulo ausente).

- [ ] **Step 3: Implementar** os templates com valores exatos: `temperature` (label "Temperatura"; `temperature` gauge °C min -20 max 60; `battery` number % min 0 max 100), `humidity` (label "Umidade"; `humidity` gauge % 0–100; `battery` number % 0–100), `weather` (label "Estação meteorológica"; `temperature` gauge °C; `humidity` gauge %; `pressure` number hPa), `generic` (label "Genérico"; fields `[]`).

- [ ] **Step 4: Rodar para ver passar** — Expected: PASS.

- [ ] **Step 5: Commit** — `feat(backend): catálogo de templates de sensor_type (#<issue>)`.

---

### Task 4: Schemas `DeviceCreate`/`DeviceResponse` + `TelemetryFieldResponse`

**Files:**
- Modify: `linx_core/shared/src/linx_shared/schemas/device.py`
- Test: `linx_core/services/control_api/tests/test_telemetry_field_schema.py`

**Interfaces:**
- Consumes: `TelemetryField` (Task 1).
- Produces: `DeviceCreate.sensor_type: str | None = Field(default=None, max_length=50)`; `DeviceResponse.sensor_type: str | None`; `DeviceResponse.telemetry_fields: list[TelemetryFieldResponse]`; `TelemetryFieldResponse` (`field_name: str`, `label: str | None`, `unit: str | None`, `chart_type: str`, `aggregation: str`, `min_value: float | None`, `max_value: float | None`, `sort_order: int`), com `model_config = ConfigDict(from_attributes=True)`.

- [ ] **Step 1: Escrever o teste que falha**

```python
# test_telemetry_field_schema.py
from linx_shared.models.telemetry_field import TelemetryField
from linx_shared.schemas.device import DeviceCreate, DeviceResponse, TelemetryFieldResponse


def test_device_create_accepts_sensor_type():
    base = dict(dev_eui="aabbccddeeff0011", app_id="00000000-0000-4000-8000-000000000000",
                join_eui="0011223344556677", app_key="00112233445566778899aabbccddeeff",
                device_profile_id="00000000-0000-4000-8000-000000000000")
    assert DeviceCreate(**base, sensor_type="temperature").sensor_type == "temperature"
    assert DeviceCreate(**base).sensor_type is None


def test_telemetry_field_response_from_attributes():
    field = TelemetryField(field_name="temperature", unit="°C", chart_type="gauge", aggregation="none", min_value=-20.0, max_value=60.0, sort_order=0)
    out = TelemetryFieldResponse.model_validate(field)
    assert out.field_name == "temperature"
    assert out.unit == "°C"
    assert out.min_value == -20.0
```

- [ ] **Step 2: Rodar para ver falhar** — Expected: FAIL (`AttributeError`/`ValidationError`).

- [ ] **Step 3: Implementar** os três schemas em `schemas/device.py`.

- [ ] **Step 4: Rodar para ver passar** — Expected: PASS.

- [ ] **Step 5: Commit** — `feat(backend): schemas de device com sensor_type e telemetry_fields (#<issue>)`.

---

### Task 5: `DeviceService.provision` materializa campos + `list_for_app` eager-load

**Files:**
- Modify: `linx_core/services/control_api/src/control_api/services/device_service.py`
- Test: `linx_core/services/control_api/tests/test_device_service_telemetry_fields.py`

**Interfaces:**
- Consumes: `resolve_sensor_type`, `TelemetryField`, `DeviceCreate.sensor_type`, `Device.telemetry_fields` (Tasks 1, 3, 4).
- Produces: `DeviceService.provision(db, chirpstack, payload)` cria linhas `TelemetryField` quando `payload.sensor_type` resolve; `400` com detail `"Unknown sensor_type"` quando não resolve; nenhuma linha quando `sensor_type` é `None`. `list_for_app` usa `selectinload(Device.telemetry_fields)`.

- [ ] **Step 1: Escrever o teste que falha**

Usar o fixture `external_context` (rota `/internal/v1/apps/{app_id}/devices` chama `DeviceService.provision`), padrão de `test_external_devices.py::test_device_create_and_delete`:

```python
def test_provision_expands_sensor_type(external_context):
    credential = external_context.credential(["devices:read", "devices:write"])
    from chirpstack_api import api
    from tests.external_helpers import PROFILE_ID
    external_context.chirpstack.profiles = [api.DeviceProfileListItem(id=PROFILE_ID, name="perfil")]
    app_id = external_context.application.id

    created = external_context_client_post(
        f"/internal/v1/apps/{app_id}/devices",
        credential,
        json={
            "dev_eui": "1122334455667788", "join_eui": "0011223344556677",
            "app_key": "00112233445566778899aabbccddeeff",
            "device_profile_id": PROFILE_ID, "sensor_type": "temperature",
        },
    )
    assert created.status_code == 201, created.text
    fields = created.json()["telemetry_fields"]
    assert [f["field_name"] for f in fields] == ["temperature", "battery"]
    assert fields[0]["chart_type"] == "gauge"

def test_provision_unknown_sensor_type_400(external_context): ...
def test_provision_null_sensor_type_no_fields(external_context): ...
def test_list_returns_telemetry_fields(external_context): ...
```

Nota de fixture: o helper `client` e o acesso às rotas externas vêm de `tests.external_helpers` (`client` global + `external_context.headers(credential)`); o POST usa `client.post(url, headers=..., json=...)`. Escrever os três testes restantes com as mesmas assertions (400 com detail `"Unknown sensor_type"`; `telemetry_fields == []`; `GET /internal/v1/apps/{app_id}/devices` retorna cada device com `telemetry_fields` populado).

- [ ] **Step 2: Rodar para ver falhar** — Expected: FAIL (`sensor_type` ignorado / campo ausente na resposta).

- [ ] **Step 3: Implementar** em `device_service.py`:
  - `provision`: antes de `db.commit()`, se `payload.sensor_type`: `template = resolve_sensor_type(payload.sensor_type)`; se `None` → `raise HTTPException(status_code=400, detail="Unknown sensor_type")`; senão `new_device.telemetry_fields = [TelemetryField(field_name=f.field_name, label=f.label, unit=f.unit, chart_type=f.chart_type, aggregation=f.aggregation, min_value=f.min, max_value=f.max, sort_order=f.sort_order) for f in template.fields]`.
  - `list_for_app`: trocar `select(Device)` por `select(Device).options(selectinload(Device.telemetry_fields))`.

- [ ] **Step 4: Rodar para ver passar** — Expected: PASS.

- [ ] **Step 5: Commit** — `feat(backend): provision expande sensor_type em telemetry_field (#<issue>)`.

---

### Task 6: Rota `GET /api/v1/sensor-types`

**Files:**
- Create: `linx_core/services/control_api/src/control_api/routes/sensor_types.py`
- Modify: `linx_core/services/control_api/src/control_api/main.py`
- Test: `linx_core/services/control_api/tests/test_sensor_types_route.py`

**Interfaces:**
- Consumes: `sensor_type_catalog()` (Task 3).
- Produces: `GET /api/v1/sensor-types` → `200` com `[{id, label, fields:[...]}]`; autenticado via `get_current_principal`, sem gate de tenant.

- [ ] **Step 1: Escrever o teste que falha**

```python
# test_sensor_types_route.py
from fastapi.testclient import TestClient
from control_api.main import app

client = TestClient(app)

def test_list_sensor_types(auth_headers):
    response = client.get("/api/v1/sensor-types", headers=auth_headers)
    assert response.status_code == 200, response.text
    items = response.json()
    assert any(item["id"] == "temperature" for item in items)
    temp = next(i for i in items if i["id"] == "temperature")
    assert temp["label"] == "Temperatura"
    assert temp["fields"][0]["field_name"] == "temperature"

def test_list_sensor_types_requires_auth():
    assert client.get("/api/v1/sensor-types").status_code in (401, 403)
```

- [ ] **Step 2: Rodar para ver falhar** — Expected: FAIL (rota 404).

- [ ] **Step 3: Implementar** rota (`router = APIRouter(prefix="/api/v1", tags=["Sensor type"])`, `@router.get("/sensor-types")` com `principal: dict | None = Depends(get_current_principal)` e retorno `sensor_type_catalog()`) e registrar no `main.py` (`application.include_router(sensor_types_router)`).

- [ ] **Step 4: Rodar para ver passar** — Expected: PASS.

- [ ] **Step 5: Commit** — `feat(backend): rota GET /api/v1/sensor-types (#<issue>)`.

---

### Task 7: Tipos de device + serviço `sensorType` + handlers MSW

**Files:**
- Modify: `client/frontend/src/services/device.ts`
- Create: `client/frontend/src/services/sensorType.ts`
- Modify: `client/frontend/src/mocks/handlers.ts`
- Test: `client/frontend/src/services/sensorType.test.ts`
- Modify: `client/frontend/src/services/device.test.ts`

**Interfaces:**
- Produces: `TelemetryFieldOutput = { field_name: string; label: string | null; unit: string | null; chart_type: 'line' | 'gauge' | 'number'; aggregation: 'none' | 'avg' | 'sum'; min_value: number | null; max_value: number | null; sort_order: number }`; `DeviceOutput` ganha `sensor_type: string | null` e `telemetry_fields: TelemetryFieldOutput[]`; `CreateDeviceInput` ganha `sensor_type?: string | null`; `sensorTypeService.list(): Promise<SensorTypeOption[]>` com `SensorTypeOption = { id: string; label: string; fields: TelemetryFieldOutput[] }`.

- [ ] **Step 1: Atualizar handlers MSW** (pré-requisito dos testes frontend, pois `onUnhandledRequest: 'error'`):
  - `MockDevice` ganha `sensor_type: string | null` e `telemetry_fields: TelemetryFieldOutput[]` (default `[]`).
  - `POST /devices` passa a ler/ecoar `sensor_type` e `telemetry_fields` no `newDevice`.
  - Novo `http.get('*/api/v1/sensor-types', () => HttpResponse.json([...]))` com os 4 tipos espelhando o catálogo do backend.

- [ ] **Step 2: Escrever o teste que falha** (`sensorType.test.ts`):

```ts
it('lists sensor types from GET /sensor-types', async () => {
  mocked.get.mockResolvedValue({ data: [{ id: 'temperature', label: 'Temperatura', fields: [] }] });
  const types = await sensorTypeService.list();
  expect(mocked.get).toHaveBeenCalledWith('/sensor-types');
  expect(types[0].id).toBe('temperature');
});
```

E atualizar `device.test.ts` `creates a device` para incluir `sensor_type: 'temperature'` no payload esperado.

- [ ] **Step 3: Rodar para ver falhar** — Run: `npm run test -- src/services/sensorType.test.ts`; Expected: FAIL (módulo ausente).

- [ ] **Step 4: Implementar** `device.ts` (tipos) + `sensorType.ts` (`import { api } from './api'; export const sensorTypeService = { list: async () => (await api.get<SensorTypeOption[]>('/sensor-types')).data }`).

- [ ] **Step 5: Rodar para ver passar** — Run: `npm run test -- src/services/sensorType.test.ts src/services/device.test.ts`; Expected: PASS.

- [ ] **Step 6: Commit** — `feat(frontend): tipos e serviço de sensor-type + handlers MSW (#<issue>)`.

---

### Task 8: Onboarding — Select `sensor_type`

**Files:**
- Modify: `client/frontend/src/pages/onboarding/OnboardingWizard.tsx`
- Test: `client/frontend/src/pages/onboarding/OnboardingWizard.test.tsx`

**Interfaces:**
- Consumes: `sensorTypeService.list()`, `CreateDeviceInput.sensor_type` (Task 7).

- [ ] **Step 1: Escrever o teste que falha**

```tsx
it('offers sensor type and submits it', async () => {
  const appId = await firstAppId();
  await decodeToStep2();
  await goToStep3();
  await userEvent.selectOptions(await screen.findByLabelText('Aplicação'), appId);
  await screen.findByRole('option', { name: 'Perfil Teste' });
  await userEvent.selectOptions(await screen.findByLabelText('Tipo de sensor'), 'temperature');
  await userEvent.click(screen.getByRole('button', { name: 'Cadastrar device' }));
  await screen.findByText('devices-page');
  const devices = await (await fetch(`${base}/devices?app_id=${appId}`)).json() as { dev_eui: string; sensor_type: string | null }[];
  const device = devices.find((d) => d.dev_eui === 'aabbccddeeff0011');
  expect(device?.sensor_type).toBe('temperature');
});
```

- [ ] **Step 2: Rodar para ver falhar** — Expected: FAIL (campo `Tipo de sensor` ausente).

- [ ] **Step 3: Implementar** em `OnboardingWizard.tsx`: adicionar `sensor_type` ao schema zod (`z.string().optional()`), um `Select` "Tipo de sensor" no passo 3 com `placeholder="Sem perfil específico"` e opções de `sensorTypeService.list()` (mapear `id`/`label`, mais a opção `generic` quando o catálogo não listar nada), carregado via `useAsyncData`; incluir `sensor_type: values.sensor_type || undefined` no payload de `deviceService.create`.

- [ ] **Step 4: Rodar para ver passar** — Run: `npm run test -- src/pages/onboarding/OnboardingWizard.test.tsx`; Expected: PASS (suíte completa do wizard).

- [ ] **Step 5: Commit** — `feat(frontend): select de sensor_type no onboarding (#<issue>)`.

---

### Task 9: Componentes `GaugeChart` + `NumberCard` + escala

**Files:**
- Create: `client/frontend/src/components/charts/GaugeChart.tsx`
- Create: `client/frontend/src/components/charts/NumberCard.tsx`
- Create: `client/frontend/src/components/charts/gaugeScale.ts`
- Test: `client/frontend/src/components/charts/GaugeChart.test.tsx`
- Test: `client/frontend/src/components/charts/NumberCard.test.tsx`
- Test: `client/frontend/src/components/charts/gaugeScale.test.ts`

**Interfaces:**
- Produces: `resolveGaugeRange(opts: { minValue?: number | null; maxValue?: number | null; unit?: string | null; values: number[] }) -> { min: number; max: number }` (prioridade: perfil → `DEFAULT_GAUGE_RANGES[unit]` → min/max observados com padding 10%); `GaugeChart({ value, min, max, unit, label })`; `NumberCard({ value, unit, label })`.

- [ ] **Step 1: Escrever os testes que falham**

```ts
// gaugeScale.test.ts
import { resolveGaugeRange } from './gaugeScale';

it('uses profile min/max first', () => {
  expect(resolveGaugeRange({ minValue: -20, maxValue: 60, unit: '°C', values: [20] })).toEqual({ min: -20, max: 60 });
});
it('falls back to per-unit default', () => {
  expect(resolveGaugeRange({ unit: '%', values: [50] })).toEqual({ min: 0, max: 100 });
});
it('derives from data when nothing declared', () => {
  const { min, max } = resolveGaugeRange({ unit: null, values: [21, 23, 22] });
  expect(min).toBeLessThan(21);
  expect(max).toBeGreaterThan(23);
});
```

```tsx
// GaugeChart.test.tsx
it('renders label, value and unit without crashing', () => {
  render(<GaugeChart value={23.5} min={-20} max={60} unit="°C" label="Temperatura" />);
  expect(screen.getByText('Temperatura')).toBeInTheDocument();
  expect(screen.getByText(/23\.5/)).toBeInTheDocument();
});
```

```tsx
// NumberCard.test.tsx
it('renders label and value', () => {
  render(<NumberCard value={45} unit="%" label="Umidade" />);
  expect(screen.getByText('Umidade')).toBeInTheDocument();
  expect(screen.getByText(/45/)).toBeInTheDocument();
});
```

`GaugeChart`/`NumberCard` recebem `value: number | null | undefined` e, quando null/undefined, renderizam placeholder `—` sem crash (cobre Review Focus #1).

- [ ] **Step 2: Rodar para ver falhar** — Expected: FAIL (módulos ausentes).

- [ ] **Step 3: Implementar** os três arquivos. `GaugeChart` usa Recharts (`RadialBarChart`) ou SVG custom; `DEFAULT_GAUGE_RANGES = { '%': [0, 100], '°C': [-20, 60], 'hPa': [950, 1050] }`; `NumberCard` é um `Card` simples com valor grande + unit.

- [ ] **Step 4: Rodar para ver passar** — Run: `npm run test -- src/components/charts/GaugeChart.test.tsx src/components/charts/NumberCard.test.tsx src/components/charts/gaugeScale.test.ts`; Expected: PASS.

- [ ] **Step 5: Commit** — `feat(frontend): componentes gauge e number com resolução de escala (#<issue>)`.

---

### Task 10: Dashboard por widget

**Files:**
- Modify: `client/frontend/src/pages/dashboard/Dashboard.tsx`
- Test: `client/frontend/src/pages/dashboard/Dashboard.test.tsx`

**Interfaces:**
- Consumes: `DeviceOutput.telemetry_fields`/`sensor_type` (Task 7), `GaugeChart`/`NumberCard`/`resolveGaugeRange` (Task 9), `TelemetryLineChart` (existente).

- [ ] **Step 1: Escrever os testes que falham** (usar `createDevice` + `renderDashboard` já existentes; a fixture `handlers` devolve telemetria com `temperature`/`humidity`):

```tsx
it('renders a gauge per mapped field for a single device', async () => { ... });
// Pré: device criado com telemetry_fields = [{field_name:'temperature', chart_type:'gauge', unit:'°C', min_value:-20, max_value:60, ...}]
// Expect: screen.findByText('Temperatura') e o gauge (sem dropdown de métrica).

it('renders fallback widgets for unmapped numeric fields', async () => { ... });
// Pré: device SEM telemetry_fields; payload tem temperature/humidity.
// Expect: heurística HEURISTIC_FIELDS mapeia temperature→gauge °C; nada some.

it('ignores nested payload objects without crashing', async () => { ... });
// Pré: payload {"env": {"temperature": 21}} via server.use(...) override.
// Expect: nenhum widget quebra; página renderiza sem erro.

it('keeps metric dropdown in all-devices mode', async () => { ... });
// Pré: dois devices; selecionar "Todos os devices".
// Expect: dropdown "Métrica" continua presente; sem gauges por device.
```

O teste de "renders a gauge" depende de o `POST /devices` do MSW (Task 7) ecoar `telemetry_fields` no device criado — confirmar antes.

- [ ] **Step 2: Rodar para ver falhar** — Expected: FAIL (comportamento ainda é dropdown de métrica).

- [ ] **Step 3: Implementar** em `Dashboard.tsx`:
  - Manter o fluxo atual para `activeDevEui === ALL_DEVICES` (dropdown de métrica + `TelemetryLineChart` multi-série).
  - Para um device específico: ler `telemetry_fields` do device selecionado; ordenar por `sort_order`; renderizar grade de widgets — `chart_type === 'gauge'` → `GaugeChart` (valor = último do campo na série; escala via `resolveGaugeRange`); `'number'` → `NumberCard`; `'line'` → `TelemetryLineChart` daquele campo.
  - Campos numéricos do payload sem linha em `telemetry_fields` → fallback: `HEURISTIC_FIELDS = { temperature: {unit:'°C', chart_type:'gauge'}, humidity: {unit:'%', chart_type:'gauge'}, battery: {unit:'%', chart_type:'number'}, pressure: {unit:'hPa', chart_type:'number'} }`; demais → `line`.

- [ ] **Step 4: Rodar para ver passar** — Run: `npm run test -- src/pages/dashboard/Dashboard.test.tsx`; Expected: PASS (suíte completa do dashboard, incluindo os testes de WebSocket/polling existentes).

- [ ] **Step 5: Commit** — `feat(frontend): dashboard por widget adaptado ao perfil (#<issue>)`.

---

### Task 11: Badge `sensor_type` no `DeviceListPage`

**Files:**
- Modify: `client/frontend/src/pages/devices/DeviceListPage.tsx`
- Test: `client/frontend/src/pages/devices/DeviceListPage.test.tsx`

**Interfaces:**
- Consumes: `DeviceOutput.sensor_type` (Task 7), `Badge` (`components/ui/Badge`).

- [ ] **Step 1: Escrever o teste que falha**

```tsx
it('shows sensor_type badge when present', async () => {
  // Pré: device com sensor_type 'temperature' na lista (via handlers MSW).
  expect(await screen.findByText('Temperatura')).toBeInTheDocument();
});
```

- [ ] **Step 2: Rodar para ver falhar** — Expected: FAIL (badge ausente).

- [ ] **Step 3: Implementar** coluna `sensor_type` na tabela (render `<Badge>{row.device.sensor_type}</Badge>` ou `—` quando null; usar o `label` humano do catálogo se disponível, senão o id cru).

- [ ] **Step 4: Rodar para ver passar** — Run: `npm run test -- src/pages/devices/DeviceListPage.test.tsx`; Expected: PASS.

- [ ] **Step 5: Commit** — `feat(frontend): badge de sensor_type na lista de devices (#<issue>)`.

---

## Self-review (resumido)

- **Spec coverage:** Tasks 1–2 (modelo+migration), 3–4 (catálogo+schemas), 5–6 (provision+rota), 7–11 (frontend: tipos/MSW, onboarding, componentes, dashboard, badge). Cobre todos os requisitos e as 3 decisões fechadas (opcional com `generic`; "Todos os devices" mantém dropdown; badge só no `DeviceListPage`).
- **Type consistency:** `TelemetryFieldOutput` (frontend) espelha `TelemetryFieldResponse` (backend); `resolve_sensor_type`/`sensor_type_catalog` (Task 3) são consumidos por Task 5/6; `resolveGaugeRange` (Task 9) por Task 10.
- **Review Focus:** itens 1 e 4 na Task 9; 2, 3 (parcialmente em Task 5), 5 na Task 10 — cada um com teste pinado.
- **Proportion:** plano ≈ spec; blocos de código restritos a assinaturas, nomes de teste e assertions com valores do spec.
