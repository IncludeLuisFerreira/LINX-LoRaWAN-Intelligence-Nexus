# control_api

Microserviço de **plano de controle** do LINX. Concentra regras, tenants,
aplicações, devices, downlinks, alertas, credenciais, webhooks e ingestão
southbound. Expõe uma API REST para o frontend/gateway, uma API externa
headless e um servidor gRPC para o Client Agent.

## Transporte e portas

| Item | Valor |
| ---- | ----- |
| REST | FastAPI/Uvicorn |
| Porta REST interna | `8000` |
| Porta REST publicada no host (Compose) | `127.0.0.1:8002:8000` |
| gRPC | `50051` (somente `expose`, nunca publicada no host) |
| Documentação REST | `/docs` apenas fora de `production` |

## Responsabilidades

- CRUD de regras (`Rule`) com sincronização assíncrona para o agente do tenant.
- CRUD de tenants, vínculos usuário/tenant e memberships.
- CRUD de aplicações e devices; criptografia de `app_key` (AES-256-GCM).
- Provisionamento assíncrono de aplicação (job + outbox no Postgres).
- Downlinks, alertas, device profiles e conexões de rede.
- Credenciais de API externa (`linx_live_...`), webhooks e log de auditoria.
- Ingestão southbound por provider (ChirpStack, TTN, Everynet, genérico).
- RPC gRPC `ReportViolation` do contrato `AgentBridge`.

## REST — rotas principais

### Regras

| Método | Rota | Descrição |
| :----: | ---- | --------- |
| `POST` | `/api/v1/rules` | Persiste a regra (exige `tenant:<id>:admin` no tenant da application) e dispara `SyncRule` ao tenant (claim + retry). |

### Tenants e members

| Método | Rota | Descrição |
| :----: | ---- | --------- |
| `POST` | `/api/v1/tenant/` | Cria tenant no Postgres e no ChirpStack. |
| `POST` | `/api/v1/tenant/provision` | Cria tenant a partir do signup Cognito (uso interno). |
| `GET` | `/api/v1/tenant` | Lista tenants visíveis ao principal. |
| `GET` | `/api/v1/tenant/{tenant_id}` | Detalha tenant. |
| `PATCH` | `/api/v1/tenant/{tenant_id}` | Atualiza tenant. |
| `DELETE` | `/api/v1/tenant/{tenant_id}` | Remove tenant e o apaga no ChirpStack. |
| `POST` | `/api/v1/tenant/{tenant_id}/members` | Cria/atualiza vínculo (admin). |
| `GET` | `/api/v1/tenant/{tenant_id}/members` | Lista vínculos (admin). |
| `DELETE` | `/api/v1/tenant/{tenant_id}/members/{user_id}` | Remove vínculo (admin). |

### Aplicações e jobs

| Método | Rota | Descrição |
| :----: | ---- | --------- |
| `POST` | `/api/v1/tenant/{tenant_id}/applications` | Cria application, provisiona RabbitMQ e enfileira job. |
| `GET` | `/api/v1/tenant/{tenant_id}/applications` | Lista applications. |
| `GET` | `/api/v1/tenant/{tenant_id}/applications/{application_id}` | Detalha application. |
| `PATCH` | `/api/v1/tenant/{tenant_id}/applications/{application_id}` | Atualiza e replica no ChirpStack. |
| `DELETE` | `/api/v1/tenant/{tenant_id}/applications/{application_id}` | Remove aplicação, container/rede e credencial RabbitMQ. |
| `POST` | `/api/v1/tenant/{tenant_id}/applications/{application_id}/provision` | Reenfileira/reaproveita job ativo (`202`). |
| `GET` | `/api/v1/tenant/{tenant_id}/applications/{application_id}/status` | Status da instância provisionada. |
| `GET` | `/api/v1/tenant/{tenant_id}/jobs/{job_id}` | Status do job de provisionamento. |

### Devices, downlinks, alertas e perfis

| Método | Rota | Descrição |
| :----: | ---- | --------- |
| `GET` | `/api/v1/device-profile/` | Lista device profiles do tenant no ChirpStack. |
| `GET` | `/api/v1/sensor-types` | Catálogo de `sensor_type` e campos/gráficos do dashboard. |
| `GET` | `/api/v1/devices?app_id=` | Lista devices da application. |
| `POST` | `/api/v1/devices` | Cria device, criptografa `app_key` e provisiona no ChirpStack. |
| `PATCH` | `/api/v1/devices/{device_id}` | Atualiza o device. |
| `DELETE` | `/api/v1/devices/{device_id}` | Remove o device e o apaga no ChirpStack. |
| `POST` | `/api/v1/downlinks` | Enfileira downlink. |
| `GET` | `/api/v1/alerts` | Lista alertas. |

`POST`/`PATCH /api/v1/devices` aceitam `sensor_type`; o control_api expande o
template em `telemetry_fields` (nome, unidade, tipo de gráfico, agregação e
escala do gauge) e serializa os campos em `GET /api/v1/devices`. Um
`sensor_type` desconhecido retorna `400`.

### Credenciais, webhooks e rede

| Método | Rota | Descrição |
| :----: | ---- | --------- |
| `POST` | `/api/v1/tenant/{t}/applications/{a}/api-keys` | Cria API key externa (segredo exibido uma vez). |
| `GET` | `/api/v1/tenant/{t}/applications/{a}/api-keys` | Lista API keys. |
| `POST` | `/api/v1/tenant/{t}/applications/{a}/api-keys/{id}/rotate` | Rotaciona. |
| `DELETE` | `/api/v1/tenant/{t}/applications/{a}/api-keys/{id}` | Revoga. |
| `POST`/`GET`/`DELETE` | `/api/v1/tenant/{t}/applications/{a}/network-connections...` | Gerencia conexões de rede. |
| `POST`/`GET`/`PATCH`/`DELETE` | `/api/v1/tenant/{t}/applications/{a}/webhooks...` | CRUD de webhooks e entregas (JWT de usuário). |

### Auditoria de mutações (#450)

Tabela `audit_log` (migração `0008` do `control_api`, sem FK para o tenant)
regista mutações 2xx com ator canónico (`user|service|edge|system`),
`action`, `resource_type/resource_id`, `request_id` e `delta` mínimo
sanitizado (denylist recursiva de segredos; nunca payload bruto). Escrita
best-effort em sessão própria; falha audita `audit.write_failed` e não
reverte a mutação. Falhas 4xx e mutações internas do `identity_api` ficam
fora de escopo.

| Método | Rota | Descrição |
| :----: | ---- | --------- |
| `GET` | `/api/v1/tenant/{tenant_id}/audit` | Lista paginada (cursor `created_at,id`) — admin do tenant/global. |
| `GET` | `/api/v1/tenant/{tenant_id}/audit/export` | Export JSONL/CSV streaming (`since`, `until`, `limit` obrigatórios). |
| `GET` | `/api/v1/admin/audit` | Lista cross-tenant — admin global/service token. |
| `GET` | `/api/v1/admin/audit/export` | Export cross-tenant, filtro opcional `tenant_id`. |

Retenção por omissão `AUDIT_LOG_RETENTION_DAYS=365`, purge em lotes com
advisory lock via `python -m control_api.audit_purge`.

### Frota de gateways compartilhados (#459)

Rotas operacionais restritas a service token, admin global ou usuário com
`TenantUser.is_gateway_admin` em tenant da allowlist
`GATEWAY_FLEET_TENANT_IDS` (CSV de UUIDs; vazio é fail-closed, UUID
malformado falha no startup). O inventário local (`gateway_inventory`, sem FK
para o ChirpStack) guarda região/frequência/capacidade; status e última
atividade vêm do `last_seen_at` do ChirpStack 4.19. Heurística: `never_seen`
sem `last_seen`, `online` <=15 min, `degraded` 15–60 min, `offline` >60 min.
Mutações auditam com `tenant_id=null`. Ver
[`docs/runbooks/gateway-fleet.md`](../../../docs/runbooks/gateway-fleet.md).

| Método | Rota | Descrição |
| :----: | ---- | --------- |
| `GET` | `/api/v1/ops/gateways` | Lista inventário/status (filtros região/frequência/status). |
| `POST` | `/api/v1/ops/gateways` | Cadastra gateway no inventário local. |
| `GET` | `/api/v1/ops/gateways/{gateway_id}` | Detalha gateway. |
| `PATCH` | `/api/v1/ops/gateways/{gateway_id}` | Atualiza metadados/capacidade. |
| `DELETE` | `/api/v1/ops/gateways/{gateway_id}` | Remove do inventário local. |
| `GET` | `/api/v1/ops/gateways/status` | Contadores por estado. |
| `GET` | `/api/v1/ops/gateways/coverage` | Cobertura e capacidade planejada. |
| `GET` | `/api/v1/ops/gateways/alerts` | Alertas de degradação/offline. |

### Ingestão southbound

| Método | Rota | Descrição |
| :----: | ---- | --------- |
| `POST` | `/api/v1/ingest/v1/{provider_type}/{connection_id}` | Recebe uplink do provider e normaliza. |

### API interna da borda — `/internal/v1`

Com `X-Linx-App-Id`, exige `X-Edge-Service-Token` igual ao
`APP_SERVICE_TOKEN` derivado daquela app; chamadas core-only sem app usam
assinatura HMAC `X-Linx-Edge-Timestamp`/`X-Linx-Edge-Signature` com
`EDGE_SERVICE_TOKEN` (ou o token legado em transição). A identidade da
credencial é revalidada no banco e o `app_id` do path precisa coincidir.

| Método | Rota | Uso |
| :----: | ---- | --- |
| `POST` | `/api-credentials/validate` | Valida `linx_live_...` para `integration_edge`/`telemetry_edge`. |
| `POST` | `/api-request-logs` | Recebe lote de auditoria do edge. |
| `GET` | `/apps/{app_id}` | Metadados da aplicação. |
| `GET`/`POST`/`DELETE` | `/apps/{app_id}/devices...` | Devices da aplicação. |
| `GET` | `/apps/{app_id}/alerts` | Alertas da aplicação. |
| `POST` | `/apps/{app_id}/devices/{dev_eui}/downlinks` | Downlink. |
| `*` | `/apps/{app_id}/webhooks...` | CRUD de webhooks e entregas. |

### Egresso de URLs controladas pelo tenant (#439)

URLs de webhook e `base_url` de provedores (TTN/Everynet) exigem `https`,
rejeitam loopback/RFC1918/link-local/metadata e formas IPv4/IPv6 não públicas,
e têm resolução DNS revalidada com IP pinado no momento do envio. Redirects
HTTP não são seguidos (`3xx` falha). O `telemetry_edge` e os adapters de
provedor aplicam a mesma política no envio de webhooks e chamadas externas.

### API externa — `/api/v1/ext/v1`

Rotas equivalentes às internas, autenticadas **somente** por
`Authorization: Bearer linx_live_...` com escopo (`apps:read`, `devices:write`,
`telemetry:read`, `webhooks:write`, etc.). Inclui OpenAPI dedicado em
`/api/v1/ext/v1/openapi.json`. No Compose o gateway encaminha esse prefixo ao
`integration_edge`, que faz proxy para as rotas internas.

## gRPC — contrato `AgentBridge`

O processo hospeda o servidor gRPC em `50051` (configurável). Do contrato
`proto/linx_agent.proto`:

| RPC | Implementação atual |
| --- | ------------------- |
| `ReportViolation` | **Implementado.** Persiste `Alert`, deduplica por `violation_id` e notifica o `notifications_api` quando a regra pede `telegram`/`email`. Exige `AGENT_REPORT_TOKEN`. |
| `GetAppConfig` | `UNIMPLEMENTED` (aposentado). |
| `IngestTelemetry` | `UNIMPLEMENTED`. |
| `SyncRule` | `UNIMPLEMENTED` no servidor; a emissão é feita pelo **cliente** `RuleSyncClient` para o agente do tenant. |

O `ReportViolation` usa `AGENT_REPORT_TOKEN` no metadado
`authorization: Bearer <token>` e exige mTLS em produção (os três caminhos
`GRPC_CA_CERT_PATH`, `GRPC_CERT_CHAIN_PATH`, `GRPC_PRIVATE_KEY_PATH`).
Nenhum RPC devolve credencial de banco.

## Sincronização de regras

`POST /api/v1/rules` grava a regra como `pending` e tenta um `SyncRule`
imediato. O destino é `TENANT_AGENT_GRPC_TARGET` ou, se vazio, o
`ApplicationInstance.host` da aplicação na porta `TENANT_AGENT_GRPC_PORT`
(padrão `50053`). Um worker opcional (`RULE_SYNC_WORKER_ENABLED`) reprocessa
regras `pending` com backoff exponencial; após `RULE_SYNC_MAX_ATTEMPTS` a
regra vira `failed` com `last_sync_error`.

O Bearer enviado é o `APP_SERVICE_TOKEN` derivado de
`APP_SERVICE_TOKEN_PEPPER` + `application_id` de destino; sem o pepper o
sync falha fechado. O receptor (`telemetry_consumer`) valida contra o seu
próprio `APP_SERVICE_TOKEN`, então um token de outra aplicação é recusado.
O cliente recusa enviar o token por canal inseguro, a menos que
`TENANT_AGENT_GRPC_ALLOW_INSECURE=true`. A troca do token estático anterior
por esse token por aplicação exige deploy coordenado de `control_api` e
`telemetry_consumer`.

## Retry de downlinks

O `DownlinkService` tenta o envio imediato no provedor. Falhas transitórias
(`ExternalServiceError`/`ProviderError`) não descartam o comando: a linha é
gravada em `downlink_queue` com o payload binário original, `f_port`,
`confirmed`, snapshot de `provider_type` e `attempts=1`, e a rota responde
`202 {"status": "queued"}`. Erros permanentes de configuração/rejeição
(`ProviderValidationError`, `ProviderPermanentError`, provedor não suportado)
retornam `502`/`400` sem entrar na fila (com `DOWNLINK_MAX_ATTEMPTS=1`, a
falha imediata retorna `502` e persiste a linha `failed`). Se a fila
`pending` da aplicação atingir `DOWNLINK_MAX_QUEUE_SIZE`, a rota responde
`503`. Um worker assíncrono
no lifespan (`DOWNLINK_WORKER_ENABLED`) drena a fila com claim atômico
(`claim_token`), backoff exponencial e estados `pending`, `sent` e `failed`.
Conexões removidas para provedores não-ChirpStack fazem o item falhar
explicitamente, sem reroteamento silencioso; linhas terminais mais antigas que
`DOWNLINK_RETENTION_SECONDS` são removidas. Os limites são configurados por
`DOWNLINK_MAX_ATTEMPTS`, `DOWNLINK_MAX_QUEUE_SIZE`,
`DOWNLINK_BACKOFF_SECONDS`, `DOWNLINK_BACKOFF_MAX_SECONDS`,
`DOWNLINK_CLAIM_TTL_SECONDS`, `DOWNLINK_RETENTION_SECONDS` e
`DOWNLINK_WORKER_INTERVAL_SECONDS`.

## Monitor de saúde dos tenants (#111)

Um worker assíncrono no lifespan do `control_api` consulta
`application_instances` (`status=running` e `port` preenchido), resolve o host
por `instance.host` ou `TENANT_HEALTH_MONITOR_HOST`, e faz
`GET http://{host}:{port}/health` com timeout configurável. Se a instância
ficar 60s contínuos sem HTTP `200`, publica `{"app_id": "<uuid>"}` em
`linx/events/container_down` com QoS 1 e `retain=false`, usando as credenciais
TLS de `MOSQUITTO_ADMIN_*`. O evento é publicado uma vez por queda e o estado
é resetado quando o tenant volta a responder `200`; sem `MOSQUITTO_ADMIN_HOST`
o monitor não inicia.

O monitor é opt-in (`TENANT_HEALTH_MONITOR_ENABLED=false` por padrão).
As variáveis `TENANT_HEALTH_MONITOR_*` ficam no `.env` compartilhado
(`linx_core/.env.example`), não em `control_api.env`: o bloco `environment`
do Compose as interpola a partir do `.env`/shell, então valores apenas no
`control_api.env` seriam ignorados. No Compose,
`TENANT_HEALTH_MONITOR_HOST` defaults para `host.docker.internal` com
`extra_hosts: host.docker.internal:host-gateway`; no modo host o default do
código é `127.0.0.1`. Em Kubernetes/DinD o acesso às portas publicadas pode
exigir configuração de rede própria; por isso o default é desligado.

## Fluxo de provisionamento

```
control_api ──(Application + ApplicationInstance PENDING + Job + job_outbox)
     │                                    │
     │                                    └── relay (jobs_worker) → RabbitMQ
     └── POST .../provision → 202 + job_id
                                             jobs_worker → gRPC → docker_provisioner
                                             status → RabbitMQ → jobs_status_worker → Postgres
```

O `DELETE` de application chama `DeprovisionApplication` no
`docker_provisioner` (quando `PROVISIONER_GRPC_HOST` está definido) antes de
remover a linha do Postgres.

## Dependências

| Dependência | Uso |
| ----------- | --- |
| Postgres | Regras, tenants, applications, devices, jobs, credenciais, webhooks. Dono da migration de `rule`. |
| RabbitMQ | Credenciais/vhosts por tenant e provisionamento. |
| Redis (`EXT_REDIS_URL`) | Rate limit da API externa. |
| ChirpStack | Device profiles, devices, tenants e applications. |
| `docker_provisioner` | Deprovisionamento no delete de aplicação. |
| `notifications_api` | Notificação de alertas. |
| Mosquitto (opcional) | Isolamento MQTT por tenant (Dynamic Security). |
| Agente do tenant (gRPC) | Recebe `SyncRule`. |

## Configuração principal

| Variável | Descrição |
| -------- | --------- |
| `DATABASE_URL` | Postgres. |
| `JWT_PUBLIC_KEY` | PEM RSA pública que valida os access JWT do `identity_api`. |
| `SERVICE_TOKEN` | Token interno aceito como `X-Service-Token`. |
| `AGENT_REPORT_TOKEN` | Token do RPC `ReportViolation` (≥ 32 chars, distinto dos demais). |
| `APP_SERVICE_TOKEN_PEPPER` | Pepper HMAC que deriva o Bearer por aplicação do `SyncRule`/`DeleteRule` gRPC. |
| `GRPC_ENABLED`, `GRPC_HOST`, `GRPC_PORT` | Servidor gRPC. |
| `GRPC_CA_CERT_PATH`, `GRPC_CERT_CHAIN_PATH`, `GRPC_PRIVATE_KEY_PATH` | mTLS (obrigatório em produção). |
| `TENANT_AGENT_GRPC_TARGET`, `TENANT_AGENT_GRPC_PORT`, `TENANT_AGENT_GRPC_TIMEOUT_SECONDS`, `TENANT_AGENT_GRPC_ALLOW_INSECURE` | Emissão de `SyncRule`/`DeleteRule` com Bearer derivado de `APP_SERVICE_TOKEN_PEPPER`. |
| `RULE_SYNC_WORKER_ENABLED`, `RULE_SYNC_*` | Retry de sincronização. |
| `DOWNLINK_WORKER_ENABLED`, `DOWNLINK_WORKER_INTERVAL_SECONDS`, `DOWNLINK_MAX_ATTEMPTS`, `DOWNLINK_MAX_QUEUE_SIZE`, `DOWNLINK_BACKOFF_SECONDS`, `DOWNLINK_BACKOFF_MAX_SECONDS`, `DOWNLINK_CLAIM_TTL_SECONDS`, `DOWNLINK_RETENTION_SECONDS` | Fila e retry de downlinks. |
| `CHIRPSTACK_HOST`, `CHIRPSTACK_API_TOKEN`, `CHIRPSTACK_USE_TLS`, `CHIRPSTACK_CA_CERT` | Integração ChirpStack. |
| `APP_KEY_ENCRYPTION_KEY` | Criptografia de `devices.app_key` (mesma do `identity_api`). |
| `RABBITMQ_*` | Credenciais por tenant e provisionamento. |
| `PROVISIONER_GRPC_HOST`, `PROVISIONER_GRPC_TIMEOUT_SECONDS`, `PROVISIONER_SERVICE_TOKEN` | Deprovisionamento Docker. |
| `NOTIFICATIONS_API_URL`, `NOTIFICATIONS_SERVICE_TOKEN`, `NOTIFICATIONS_TIMEOUT_SECONDS` | Notificações. |
| `MOSQUITTO_ADMIN_*`, `MOSQUITTO_TENANT_SECRET` | Isolamento MQTT por tenant e publicação do evento `container_down`. |
| `TENANT_HEALTH_MONITOR_ENABLED`, `TENANT_HEALTH_MONITOR_INTERVAL_SECONDS`, `TENANT_HEALTH_MONITOR_TIMEOUT_SECONDS`, `TENANT_HEALTH_MONITOR_DOWN_THRESHOLD_SECONDS`, `TENANT_HEALTH_MONITOR_HOST` | Monitor de `/health` dos tenants e evento `container_down`. |
| `LINX_KEY_PEPPER`, `LINX_ENCRYPTION_KEY`, `EDGE_SERVICE_TOKEN`, `EXT_REDIS_URL`, `EXT_CACHE_TTL_SECONDS`, `EXT_API_RATE_LIMIT_DEFAULT`, `EXT_RATE_LIMIT_FAIL_OPEN` | API externa e borda; `EDGE_SERVICE_TOKEN` assina chamadas HMAC core-only. |

## Como rodar e testar

```bash
poetry -C services/control_api install
poetry -C services/control_api run uvicorn control_api.main:app --port 8002

# testes (exigem Postgres com as migrations aplicadas)
poetry -C services/control_api run pytest
```

## Relações com outros serviços

- **identity_api**: fornece os JWT; o `control_api` não consulta usuários.
- **docker_provisioner**: alvo do deprovisionamento no delete.
- **jobs_worker / jobs_status_worker**: executam e persistem o provisionamento.
- **notifications_api**: destino dos alertas disparados por `ReportViolation`.
- **integration_edge**: chama `/internal/v1` para validar API keys e registrar
  auditoria; faz proxy das rotas externas.
- **telemetry_edge**: valida credenciais no `/internal/v1` e compartilha o
  Postgres apenas para configuração de webhooks.
