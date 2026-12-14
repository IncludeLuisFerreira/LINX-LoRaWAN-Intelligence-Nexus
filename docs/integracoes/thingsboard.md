# Integração de saída com o ThingsBoard

O LINX pode publicar a telemetria que já coleta e persiste em um **ThingsBoard**
externo, por aplicação. O LINX continua sendo a **fonte da verdade**; o board é
um destino de visualização/gestão (sink) e não alimenta o LINX de volta.

> Escopo atual: integração **one-way** (LINX → ThingsBoard), por **Device HTTP
> API**, com configuração pela UI do LINX. Comandos, sincronização de cadastro
> e gestão de sensores a partir do ThingsBoard **não** fazem parte desta entrega.

## 1. Fluxo

```mermaid
flowchart LR
    S[Sensor LoRaWAN] --> G[Gateway]
    G --> CS[ChirpStack]
    CS --> MQTT[MQTT]
    MQTT --> RT[routing]
    RT --> RMQ[RabbitMQ linx.telemetry.app]
    RMQ --> TE[telemetry_edge]
    TE --> TS[(TimescaleDB central)]
    TE --> SSE[SSE / histórico]
    TE --> WH[Webhooks]
    TE --> BQ[Redis linx.telemetry.boards.app]
    BQ --> BW[BoardWorker]
    BW --> TB[ThingsBoard Device HTTP API]
```

O `telemetry_edge` consome o stream central, grava no store e faz fan-out. Além
do SSE/histórico/webhooks já existentes, ele enfileira cada evento em uma lista
Redis por aplicação para a integração de board.

## 2. Como o usuário configura

### 2.1 No ThingsBoard

1. Crie um **device** com nome **igual ao `dev_eui`** do sensor
   (ex.: `aabbccddeeff0011`).
2. Abra **Manage credentials** e copie o **access token** do device.
3. Garanta que o LINX alcança a URL do ThingsBoard **de dentro do container**
   `telemetry_edge` (em Docker local, ex.: `http://tb-demo:9090`).

### 2.2 No LINX (UI)

1. Abra a aplicação → aba **Integrações**.
2. No card **Integração ThingsBoard**, clique em **Conectar ThingsBoard**.
3. Informe a URL do ThingsBoard e cole o token no device correspondente.
4. Salve. O card passa a mostrar URL, status, devices com token e ações
   **Editar integração**, **Entregas**, **Desabilitar** e **Excluir**.
5. Acompanhe em **Entregas**: `status`, tentativas, código HTTP, erro e horário.

Para trocar o token de um device, use **Editar integração → Novo token**. Os
demais tokens são preservados. Para parar um device, use **Remover token**.

### 2.3 Via API (alternativa)

```bash
curl -s -X POST \
  "http://127.0.0.1:8000/api/v1/tenant/$TENANT/applications/$APP/board-integrations" \
  -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{
    "kind": "thingsboard",
    "config": {"base_url": "http://tb-demo:9090", "mode": "device_token"},
    "credentials": {"device_tokens": {"aabbccddeeff0011": "<access-token>"}}
  }'
```

Rotas:

| Método | Rota | Uso |
| --- | --- | --- |
| `GET` | `/api/v1/tenant/{t}/applications/{a}/board-integrations` | lista (sem token) |
| `POST` | idem | cria (uma por `kind`/aplicação) |
| `PATCH` | `.../{id}` | URL, `enabled`, tokens (merge) e `remove_device_euis` |
| `DELETE` | `.../{id}` | remove integração + entregas |
| `GET` | `.../{id}/deliveries?limit=20` | últimas entregas |
| `GET` | `/api/v1/devices?app_id={a}` | devices para mapear tokens |

`PATCH` com `credentials.device_tokens` **mescla** com os tokens existentes.
Para remover, envie `remove_device_euis: ["<dev_eui>"]`.

## 3. Contrato de saída

Somente valores **numéricos** do payload normalizado viram telemetria:

```json
[
  {
    "ts": 1797216359925,
    "values": {"temperature": 23.5, "humidity": 61, "rssi": -72, "snr": 7.5}
  }
]
```

- `ts` em milissegundos, a partir do timestamp do evento.
- Strings (`payload_raw`, `provider`, `network_connection_id`) são descartadas.
- Sem nenhum numérico, o evento é ignorado (`board.event_skipped`).
- `rssi`/`snr` podem ser desligados por `config.send_radio=false`.
- `config.device_map` permite mapear `dev_eui` para outro nome de device no TB;
  nesse caso o token também deve ser cadastrado com esse nome.

Envelope interno (`OutboundTelemetry`): `app_id`, `device_name`, `event_type`,
`timestamp_ms`, `values`, `rssi`, `snr`, `envelope_id`.

## 4. Modelo de dados

| Tabela | Papel |
| --- | --- |
| `board_integrations` | integração por aplicação: `kind`, `enabled`, `config` JSONB, `credentials_encrypted`, timestamps |
| `board_deliveries` | uma linha por `(integration_id, event_id)`: status, tentativas, HTTP, erro, próximo retry |

- `kind` não tem CHECK no banco; o schema aceita `thingsboard` e o registry de
  adapters valida. Um novo board não exige migration.
- Credenciais são cifradas com `LINX_ENCRYPTION_KEY` e nunca retornadas pela API.
- `UNIQUE (integration_id, event_id)` garante idempotência.

## 5. Pipeline, batching e retry

1. `Fanout.publish` grava o evento também em
   `linx.telemetry.boards.{app_id}`.
2. `BoardWorker` drena até `board_worker_batch_size` (50) eventos por app.
3. `IntegrationCache` resolve integrações habilitadas com TTL de 30s.
4. Eventos são agrupados por device e enviados em um `POST` por device.
5. Cada evento ganha uma linha `board_deliveries`; sucesso/dead não são
   reenviados.
6. Falha transitória (`429`, `5xx`, rede) agenda **um** retry por lote no ZSET
   `linx.telemetry.board.retries`, com backoff 5s, 25s, 2min, 10min, 30min,
   1h… até 8 tentativas.
7. `401/403/404` vira `dead` sem retry; corrigir o token não ressuscita eventos
   antigos.
8. Mesmo `event_id` e `ts` em todas as tentativas → o ThingsBoard sobrescreve o
   mesmo ponto (sem duplicar).

## 6. Componentes

| Caminho | Responsabilidade |
| --- | --- |
| `linx_shared/models/board_integration.py` | configuração da integração |
| `linx_shared/models/board_delivery.py` | estado das entregas |
| `control_api/routes/board_integrations.py` | CRUD JWT + entregas |
| `telemetry_edge/boards/contract.py` | contrato interno de saída |
| `telemetry_edge/boards/base.py` | protocolo `BoardAdapter` |
| `telemetry_edge/boards/thingsboard.py` | Device HTTP API |
| `telemetry_edge/boards/registry.py` | seleção do adaptador por `kind` |
| `telemetry_edge/board_dispatch.py` | cache, dispatcher, worker e retry |
| `telemetry_edge/board_repository.py` | persistência/decifra de credenciais |
| `telemetry_edge/fanout.py` | enfileiramento por aplicação |
| `client/frontend/.../BoardIntegrationCard.tsx` | configuração pela UI |

## 7. Configuração e operação

Variáveis relevantes no `telemetry_edge`:

| Variável | Default | Uso |
| --- | --- | --- |
| `LINX_ENCRYPTION_KEY` | — (obrigatória) | cifrar/decifrar tokens |
| `WEBHOOK_DB_URL` | — | Postgres principal (integrações/entregas) |
| `EXT_REDIS_URL` | — | filas de fan-out/boards e retry |
| `BOARD_HTTP_TIMEOUT_SECONDS` | `10` | timeout do POST ao board |
| `BOARD_WORKER_BATCH_SIZE` | `50` | eventos drenados por ciclo |
| `BOARD_WORKER_POLL_SECONDS` | `1` | pausa do worker |
| `BOARD_RETRY_*` | `1`/`50` | executor de retry |
| `BOARD_CACHE_TTL_SECONDS` | `30` | cache de integrações |

No ambiente local, `linx_core/docker-compose.yml` inclui `timescaledb-central` e
`telemetry_edge`; `scripts/dev-stack.sh` sobe ambos no `make dev-up`.

## 8. Demo automatizada e dashboard

O script `scripts/board_demo.py` automatiza a conta admin:

1. login no LINX, escolha do tenant;
2. garantia de aplicação e sensor;
3. login no ThingsBoard, garantia do device e do access token;
4. criação/atualização de um dashboard com tabela de leituras recentes e
   gráficos de temperatura/umidade;
5. criação/atualização da integração `thingsboard`;
6. loop de uplinks MQTT (Ctrl+C encerra).

```bash
cd /home/includeluisferreira/Documentos/projetos/reais/Linx
TB_INTERNAL_URL=http://tb-demo:9090 python3 scripts/board_demo.py
```

O dashboard é criado a partir de um template existente no ThingsBoard
(`Thermostats` por default) e reduzido a três widgets com alias `singleEntity`
para o device da demo. Em outro ThingsBoard, ajuste `TB_TEMPLATE_DASHBOARD` ou
crie manualmente o dashboard.

## 9. Diagnóstico

| Sintoma | Causa provável | Ação |
| --- | --- | --- |
| sem entregas | device sem token, payload sem números, integração desabilitada, worker parado | revisar card/logs do `telemetry_edge` |
| `dead` | token inválido/revogado, device removido (`401/403/404`) | atualizar token no card |
| `failed` | `429`/`5xx`/rede | aguardar retry; conferir TB |
| `success` sem dado no TB | device diferente do token, dashboard noutro device | revisar nome/alias |
| `board.device_unmapped` no log | `dev_eui` sem token | mapear token no card |
| `board.encryption_key_missing` | `LINX_ENCRYPTION_KEY` ausente no `telemetry_edge` | configurar segredo |

## 10. Segurança

- Tokens cifrados em repouso; nunca em logs nem em respostas da API.
- Respostas expõem apenas `has_credentials` e `device_euis`.
- CRUD exige JWT com acesso ao tenant; isolamento por `application_id`.
- `base_url` deve ser HTTPS em produção; o LINX precisa alcançar o board.
- Rotacione tokens no ThingsBoard e atualize no card do LINX.

## 11. Limitações atuais e próximos passos

- One-way: o ThingsBoard não cria/edita/exclui sensores no LINX.
- Não há comandos/downlinks a partir do ThingsBoard.
- Device no ThingsBoard é pré-criado pelo usuário (ou pelo script de demo).
- Sem sincronização de atributos/nome entre LINX e board.
- Gateway MQTT do ThingsBoard não é usado (Device HTTP API por token).
- Dashboard automático existe apenas no script de demo, não no backend/UI.

Evoluções possíveis: provisionamento automático de device/dashboard no TB,
vínculo persistido LINX ↔ TB, comandos TB → LINX e reconciliação de estado.
