# Design — Dashboard adaptativo por perfil de sensor

**Data:** 2026-12-13
**Issue:** a criar (design precede a issue de implementação)
**Branch:** a definir (worktree isolado, a partir de `origin/develop`)
**Destino final deste documento:** `docs/superpowers/specs/2026-12-13-dashboard-sensor-profile-design.md`

## Intenção e contexto

O dashboard do React (`client/frontend/src/pages/dashboard/Dashboard.tsx`) hoje é
genérico: descobre chaves numéricas do `payload` de telemetria
(`numericMetrics`) e desenha um gráfico de linha da métrica selecionada em um
dropdown. Não há noção semântica de *o quê* o sensor mede. O objetivo é fazer o
dashboard se adaptar ao perfil do sensor — sensor de temperatura mostra métricas
e gráficos de temperatura (gauge com °C), umidade vira %, contadores viram
cartão numérico — com adaptação automática por tipo de sensor; a montagem manual
de widgets fica para uma issue posterior.

**Fatos do reconhecimento:**

- **Não existe "perfil de sensor" semântico hoje.** O `device_profile_id` do
  `Device` é o device profile LoRaWAN do ChirpStack (configuração de rádio), não
  diz o que o sensor mede.
- **O payload é JSON livre** (`payload` JSONB, `string payload` no proto
  `linx_agent.proto`). O backend não conhece as chaves.
- **Devices** vivem no `control_api` (DB core compartilhado; o model `Device`
  está em `linx_shared/models/device.py` e suas migrations em
  `identity_api/migrations/versions/`). Rota: `GET/POST/PATCH/DELETE
  /api/v1/devices` em `control_api/routes/devices.py`; `DeviceService.provision`
  em `control_api/services/device_service.py`.
- **Telemetria** vive no DB isolado por aplicação (TimescaleDB), servida pelo
  `telemetry_edge` (`/apps/{app_id}/devices/{dev_eui}/telemetry`), proxied pelo
  `integration_edge`. O frontend já combina as duas fontes
  (`deviceService.listByApp` + `telemetryService.history`).
- **Onboarding** (`client/frontend/src/pages/onboarding/OnboardingWizard.tsx`)
  lê QR Code TR005 e cria o device via `deviceService.create` (3 passos). É o
  ponto natural para declarar o tipo do sensor.
- **Widgets v1:** só `line` (já existe `TelemetryLineChart`), `gauge` e `number`
  (novos). GPS/mapa e threshold/alerta ficam de fora.

## Objetivos

1. Modelar o perfil semântico **no backend, por campo, escopado ao device**,
   via tabela `telemetry_field` (decisão do humano: tabela desde já para não
   migrar quando a edição manual chegar).
2. Declarar o `sensor_type` **no onboarding**; ao provisionar, o backend expande
   o template do tipo em linhas `telemetry_field`.
3. Renderizar o dashboard por widget conforme o campo: `gauge`, `number`, `line`.
4. Campos do payload **não mapeados** no perfil continuam visíveis via
   inferência heurística (fallback), sem sumir dado do usuário.

## Não-objetivos / anti-objetivos

- Montagem manual de widgets (o usuário editar quais widgets vê) — issue futura.
- GPS/mapa, threshold/alerta, unidades compostas, transformações de payload.
- Migrar ou alterar o schema de telemetria (payload continua JSON livre).
- Tocar o fluxo de rules/alertas, downlink, ou o contrato gRPC
  (`linx_agent.proto`).
- Edição de templates de sensor type via UI/banco — por ora o catálogo é código.

## Abordagens consideradas

1. **Inferência heurística pura (só frontend).** Mapa `nome do campo → unidade/
   tipo` no cliente. Zero backend, mas frágil (campo `t1` não é reconhecido) e
   não escala. Descartada pelo humano.
2. **Perfil semântico declarado no backend (escolhida).** Tabela
   `telemetry_field` + `sensor_type` no device, template expandido no
   provisionamento, dashboard renderiza por campo. Fonte de verdade explícita.
3. **Híbrido (B + inferência).** B como fonte de verdade, inferência só como
   fallback para campos não mapeados. É exatamente o que o humano pediu: a
   escolha foi **B**, com o fallback de A restrito a campos fora do perfil.

## Decisões

### Modelo de dados

- **`Device.sensor_type`** (`linx_shared/models/device.py`): `str | None`
  (`String(50)`, nullable). Representa **apenas o template/preset inicial**
  aplicado no provisionamento (origem do seed) e serve como rótulo informativo
  em listas. **Não é uma classificação rígida do device**: um device multisensor
  pode ter `sensor_type` nulo ou `generic` e depender inteiramente das linhas de
  `telemetry_field`. A fonte de verdade para exibição são sempre as linhas de
  `telemetry_field`, nunca `sensor_type`.
- **`TelemetryField`** (`linx_shared/models/telemetry_field.py`): tabela
  `telemetry_field`, colunas:

  - `id` UUID PK default `uuid.uuid4`
  - `device_id` UUID FK `device.id ON DELETE CASCADE`, `index=True`, not null
  - `field_name` `String(100)` not null — a chave no `payload`
  - `label` `String(100)` nullable — rótulo de exibição
  - `unit` `String(20)` nullable — ex.: `°C`, `%`, `hPa`
  - `chart_type` `String(20)` not null, default `line` — `line | gauge | number`
  - `aggregation` `String(20)` not null, default `none` — `none | avg | sum`
  - `min_value` `Float` nullable — faixa inferior do gauge (ver Escala do gauge)
  - `max_value` `Float` nullable — faixa superior do gauge (ver Escala do gauge)
  - `sort_order` `Integer` not null, default `0`
  - UNIQUE `(device_id, field_name)`
  - CheckConstraint para `chart_type` e `aggregation` (mesmo padrão de
    `Rule`/`Alert` em `control_api/models.py`)

- **Localização do model:** `linx_shared/models/` (é metadado de device, como
  `nickname`), com relação `Device.telemetry_fields` (`cascade="all,
  delete-orphan"`) e `Device.sensor_type` no próprio `Device`.
- **Migration:** segue o precedente das tabelas de device. O revisor confirmou
  que há **duas cadeias Alembic** no mesmo DB core: `identity_api` usa a
  `alembic_version` padrão (dono de `devices`/`application`/
  `network_connections`) e `control_api` usa `alembic_version_control_api`
  (dono de `rule`/`alert`). Como `telemetry_field` faz FK em `device.id`, a
  revisão nova entra na **cadeia `identity_api/migrations/versions/`**
  (down-revision = head atual dessa cadeia). Verificar o head exato antes de
  gerar o arquivo.

### Catálogo de tipos (templates)

- `control_api/sensor_types.py`: dict `SENSOR_TYPE_TEMPLATES: dict[str,
  SensorTypeTemplate]`, com `SensorTypeTemplate = {label: str, fields:
  list[FieldDef]}` e `FieldDef = {field_name, label, unit, chart_type,
  aggregation, min, max, sort_order}` (`min`/`max` opcionais, ver Escala do
  gauge). É código, não banco (produto tem poucos tipos; edição de templates é
  fora de escopo). O `label` do template ("Temperatura", "Umidade"…) é a fonte do
  `label` devolvido por `GET /api/v1/sensor-types`.
- Tipos iniciais mínimos (valores ilustrativos, ajustáveis na fase de plan):
  - `temperature`: `label="Temperatura"`, campos `temp` (gauge, °C, min=-20,
    max=60) e `battery` (number, %, 0–100)
  - `humidity`: `label="Umidade"`, campos `hum` (gauge, %, 0–100) e `battery`
    (number, %, 0–100)
  - `weather`: `label="Estação meteorológica"`, campos `temp` (gauge, °C),
    `hum` (gauge, %), `pressure` (number, hPa)
  - `generic`: `label="Genérico"`, campos `[]` → tudo cai no fallback
- O conjunto exato de tipos/campos fica para o implementador ajustar com o
  humano na fase de plan (não bloqueia o desenho).

### Extração de `field_name` no payload JSONB

Na v1, o casamento entre payload e perfil é por **chave de primeiro nível, com
string exata**, sem transformação de payload ou de unidade:

- Só são consideradas **chaves numéricas de primeiro nível** do `payload`
  (JSONB) — exatamente o que `numericMetrics` já faz hoje via
  `Object.entries(payload)` filtrando `typeof value === 'number' && isFinite`.
- O valor é casado com `telemetry_field.field_name` por igualdade de string
  (`payload[field_name]`). Sem `lower()`/alias/glossário na v1.
- **Payload aninhado** (ex.: `{"env": {"temp": 21}}`): não é percorrido na v1.
  A chave `env` é objeto, não numérica → ignorada; o campo `temp` interno não é
  resolvido a menos que o payload venha achatado (`{"temp": 21}`). Documentado
  como limitação conhecida; achatar/normalizar payload é fora de escopo.
- **Chaves extras** (numéricas, sem linha em `telemetry_field`): caem no
  fallback heurístico (ver Frontend), nunca são descartadas.
- **Valor não numérico** casado com um `field_name` (string/bool/null): os
  widgets v1 (`gauge`/`number`/`line`) consomem só valores numéricos; o campo
  não renderiza na v1 (não quebra a grade).

### Escala do gauge (`min` / `max`)

O gauge **nunca assume faixa arbitrária `0..100` para qualquer grandeza**. A
faixa é resolvida nesta ordem (primeiro que existir vence):

1. **Perfil do campo:** `telemetry_field.min_value` / `max_value` (nullable),
   materializados do template `FieldDef.min`/`max` no provisionamento. Faixa
   explícita do domínio (ex.: temperatura ambiente -20..60 °C).
2. **Padrão por unidade no frontend:** mapa `DEFAULT_GAUGE_RANGES` no cliente
   (ex.: `%` → 0..100, `°C` → -20..60, `hPa` → 950..1050) para quando o perfil
   não declarar.
3. **Derivado dos dados:** min/max observados na série com folga (padding), como
   último recurso — evita escala arbitrária quando nada foi declarado.

`min_value`/`max_value` são metadados no perfil do campo (persistidos para a
edição manual futura); o `telemetry_edge` não participa dessa resolução.

### Semântica de `aggregation` na v1

`aggregation` (`none | avg | sum`) é registrada em `telemetry_field` **apenas
como metadado para uso futuro**. Na v1:

- Nenhuma consulta ou agregação do `telemetry_edge` é alterada.
- A renderização usa sempre o **último valor** da série (`gauge`/`number`) ou a
  série crua (`line`), independente do valor de `aggregation`.
- `avg`/`sum` passam a valer quando a edição manual/widgets derivados chegarem
  (ex.: `number` com "média da última hora"). Manter a coluna agora evita
  migração depois — mesmo motivo da decisão "tabela desde já".

### API (`control_api`)

- **`GET /api/v1/sensor-types`** (rota nova `control_api/routes/sensor_types.py`):
  retorna `[{id, label, fields: [{field_name, label, unit, chart_type,
  aggregation, min, max}]}]` lido do catálogo. Serve o dropdown do onboarding (o
  frontend usa `id`/`label`; `fields` é exposto para a edição manual futura).
  Autenticado via `get_current_principal`, **sem gate de tenant** — é um
  catálogo global estático; o onboarding já roda em contexto autenticado.
- **`DeviceCreate`** (`linx_shared/schemas/device.py`) ganha
  `sensor_type: str | None = None` (preset inicial, opcional). Se informado e
  válido no catálogo, `DeviceService.provision` materializa as linhas
  `TelemetryField` (template → linhas com `device_id` do novo device, incluindo
  `min_value`/`max_value` quando o template declarar). Se inválido → 422/400. Se
  `None` → sem linhas (fallback assume). `sensor_type` nunca é fonte de verdade
  da renderização; só seed + rótulo.
- **`DeviceResponse`** ganha `sensor_type: str | None` e
  `telemetry_fields: list[TelemetryFieldResponse]` (novo schema
  `TelemetryFieldResponse` com os mesmos campos do model, sem `device_id`,
  incluindo `min_value`/`max_value`). Resolvido via a relação
  `Device.telemetry_fields`; o `from_attributes` do response aninha a lista.

### Frontend

- **Onboarding:** novo `Select` "Tipo de sensor" no passo 3, populado por
  `GET /sensor-types`. `sensor_type` é **opcional**; o Select oferece a opção
  explícita "Genérico" (`generic`) para "sem perfil específico". `sensor_type`
  entra no `schema` do zod e no payload do `deviceService.create` (novo campo
  `CreateDeviceInput.sensor_type`, opcional).
- **`deviceService`** (`services/device.ts`): `DeviceOutput` ganha
  `sensor_type` e `telemetry_fields`.
- **`DeviceListPage`**: mostra o `sensor_type` como badge informativo na lista
  de devices (quando não-nulo). `ApplicationDetailPage` fica fora de escopo.
- **Dashboard:** troca o dropdown de métrica + gráfico único por uma grade de
  widgets por campo, quando **um device específico** está selecionado:
  - `gauge` → novo componente `components/charts/GaugeChart.tsx` (Recharts
    RadialBarChart ou custom), valor mais recente + `unit` + `label`, com a
    escala resolvida conforme "Escala do gauge" (perfil → padrão por unidade →
    derivado dos dados). Nunca `0..100` fixo.
  - `number` → `components/charts/NumberCard.tsx`, valor mais recente + `unit` +
    `label`. (`aggregation` é metadado; renderização v1 usa só o último valor,
    ver "Semântica de aggregation na v1".)
  - `line` → `TelemetryLineChart` existente, para aquele campo.
- **Campos não mapeados (fallback):** chaves numéricas do payload sem linha
  correspondente em `telemetry_fields` renderizam como widget `line` com o nome
  da chave como rótulo, mais uma tabela heurística leve no frontend
  (`HEURISTIC_FIELDS`: `temp`→°C gauge, `hum`→% gauge, `battery`→% number,
  `pressure`→hPa number) aplicada só a esses campos. Preserva o comportamento
  atual (nada some).
- **Modo "Todos os devices":** confirmado pelo humano — mantém o comportamento
  atual (dropdown de métrica + gráfico de linha multi-série por device), sem
  widgets `gauge`/`number`, que só fazem sentido para um device. Widgets por
  campo aparecem apenas no device individual.

### Fronteira `control_api` ↔ `telemetry_edge` / `integration_edge` e segurança

O merge entre perfil e telemetria é **feito no frontend, com os dados já
carregados**, sem novo join cross-service e sem novo endpoint no `telemetry_edge`
na v1:

- O `control_api` (DB core) entrega devices + `telemetry_fields` via
  `GET /api/v1/devices` (autenticado, escopo por tenant via
  `ensure_tenant_access` — o mesmo filtro de `Device` de hoje).
- O `telemetry_edge` (DB isolado por app, TimescaleDB) entrega o histórico via
  `integration_edge` (`/apps/{app_id}/.../telemetry`), já escopado pelo
  `app_id` da rota e por `require_read_access`.
- O frontend cruza `telemetry_field` × série por `dev_eui` + `field_name`,
  usando exatamente os dados que já busca hoje (`deviceService.listByApp` +
  `telemetryService.history`). Nenhum dado novo cruza a fronteira; não há
  expansão de privilégio: quem não via o device (tenant) continua não vendo, e o
  `telemetry_edge` permanece fechado por aplicação.
- Antes de criar a migration, verificar o **head correto** da cadeia
  `identity_api` (duas cadeias Alembic no mesmo DB, ver "Modelo de dados").

### Escopo de widgets v1 (confirmado pelo humano)

`line`, `gauge`, `number`. GPS/mapa e threshold/alerta ficam para depois.

## Restrições

- Trabalhar em `git worktree` isolado, branch a partir de `origin/develop`
  atualizada; nunca no working tree principal nem em branch de outra task.
- Convenção: `git add` explícito por arquivo; commits Conventional Commits com a
  issue; PR em português.
- Validar: `pytest` (backend, `pyproject.toml`) e `npm run test`/`npm run lint`
  (frontend, `client/frontend/`). Não declarar sucesso sem executar.
- Não commitar/pushar/abrir PR sem autorização expressa do humano.

## O que fica para o implementador

- Confirmar o head exato da cadeia `identity_api/migrations` (dona de `devices`)
  antes de gerar a migration de `telemetry_field` + coluna `sensor_type`.
- Fechar o conjunto exato de sensor types/templates (labels, unidades,
  `min`/`max`) com o humano.
- Seguir o plan gerado após a aprovação deste design (skill `writing-plans`).
- Se o Postgres de teste não subir, registrar o bloqueio em vez de declarar
  sucesso.
