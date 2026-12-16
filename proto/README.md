# Contratos gRPC

Os contratos gRPC da plataforma ficam em `proto/` e os stubs Python são
versionados no pacote compartilhado `linx_shared.grpc`
(`linx_core/shared/src/linx_shared/grpc/`). O pacote `linx_shared` é o dono
único dos stubs; não há cópia gerada em `middleware/` nem em `client/`.

| Contrato | Serviço | Porta padrão | Stubs |
| -------- | ------- | ------------ | ----- |
| `linx_agent.proto` | `AgentBridge` | `50051` (servidor do `control_api`) | `linx_agent_pb2`, `linx_agent_pb2_grpc` |
| `linx_docker_provisioner.proto` | `DockerProvisioner` | `50052` (rede interna do Compose) | `linx_docker_provisioner_pb2`, `linx_docker_provisioner_pb2_grpc` |

## `proto/linx_agent.proto`

Contrato compartilhado entre o **Linx Core** (plano de controle) e o agente do
tenant. Define o serviço `AgentBridge`, com RPCs bidirecionais: cada lado expõe
um servidor gRPC conforme o RPC.

Definido na issue
[#19](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/19).
A geração dos stubs é da issue #20.

## Serviço `AgentBridge`

| RPC | Request | Response | Direção | Uso |
| --- | ------- | -------- | ------- | --- |
| `GetAppConfig` | `AppId` | `AppConfig` | Agente → SaaS | **Depreciado em 2026-12-04** (#336); sem host em runtime. |
| `IngestTelemetry` | `TelemetryEvent` | `Ack` | SaaS → Agente | Caminho de ingestão do Sprint 3. |
| `SyncRule` | `Rule` | `Ack` | SaaS → Agente | Replicar regra ao tenant (S6); emissor no `control_api`. |
| `DeleteRule` | `RuleId` | `Ack` | SaaS → Agente | Remover regra do tenant (#418); emissor no `control_api`, receptor no `telemetry_consumer`. |
| `ReportViolation` | `Violation` | `Ack` | Agente → SaaS | Notificar violação; hospedado pelo `control_api`. |

> **Deprecação (2026-12-04, #336):** o `agent_bridge` foi removido como
> serviço de runtime; `GetAppConfig` deixa de existir e nenhum host devolve
> `db_password`. O RPC continua declarado no `.proto` para compatibilidade do
> contrato e dos stubs. `ReportViolation` é hospedado pelo `control_api`
> (cliente no tenant: #95); `SyncRule` e `DeleteRule` são emitidos pelo
> `control_api` para o tenant (receptor: `telemetry_consumer`, #98/#418).

> **Quem consome:** o `control_api` usa `linx_agent_pb2_grpc` para hospedar
> `ReportViolation` e para emitir `SyncRule`/`DeleteRule`; o
> `jobs_worker`/`jobs_status_worker`
> usam o contrato do provisioner. O `telemetry_consumer` consome
> `linx_shared.grpc` via path dependency (#215); o middleware `routing` usa
> `linx_shared` (logging, messaging e config), não os stubs gRPC.

> **Nota sobre direção (bidirecional):** o contrato é único, mas cada lado
> expõe um servidor gRPC conforme o RPC. O **plano de controle**
> (`control_api`, porta `50051`) hospeda `ReportViolation`; o **agente no
> tenant** ([`telemetry_consumer`](../client/services/telemetry_consumer/README.md),
> porta `50053`) hospeda `SyncRule`/`DeleteRule`. A persistência de telemetria
> no caminho atual é feita pelo `telemetry_consumer`, que consome o RabbitMQ e
> grava no TimescaleDB — não pelo RPC `IngestTelemetry`.
>
> O `control_api` mantém um outbox (`rule_deletion`) para reenviar
> `DeleteRule` quando o tenant está offline (#418).

> **Segurança:** `GetAppConfig` foi removido do runtime; nenhum RPC do plano
> de controle devolve credencial de banco. `ReportViolation` exige o metadado
> `authorization: Bearer <AGENT_REPORT_TOKEN>` (mín. 32 chars, distinto dos
> demais tokens); mTLS é obrigatório em produção e opcional em dev local —
> geração em `scripts/gen-grpc-certs.sh` (host default `control_api`, cliente
> `linx-tenant-agent`).

## Mensagens

### `AppId`

| Campo    | Tipo   | # | Descrição                       |
| -------- | ------ | - | ------------------------------- |
| `app_id` | string | 1 | Identificador UUID da aplicação |

### `AppConfig`

| Campo         | Tipo   | # | Descrição                                |
| ------------- | ------ | - | ---------------------------------------- |
| `app_id`      | string | 1 | Identificador UUID da aplicação          |
| `db_host`     | string | 2 | Host do TimescaleDB do tenant            |
| `db_port`     | uint32 | 3 | Porta do TimescaleDB                     |
| `db_name`     | string | 4 | Nome do banco do tenant                  |
| `db_user`     | string | 5 | Usuário do banco                         |
| `db_password` | string | 6 | Senha do banco                           |
| `mqtt_topic`  | string | 7 | Tópico MQTT de assinatura (`application/<app_id>/device/+/event/up`) |

### `TelemetryEvent`

| Campo       | Tipo                     | # | Descrição                                  |
| ----------- | ------------------------ | - | ------------------------------------------ |
| `dev_eui`   | string                   | 1 | DevEUI do dispositivo (TEXT no schema)     |
| `timestamp` | `google.protobuf.Timestamp` | 2 | Instante do uplink (TIMESTAMPTZ)         |
| `payload`   | string                   | 3 | Payload JSON (JSONB no schema)             |
| `rssi`      | int32                    | 4 | RSSI (INT no schema)                       |
| `snr`       | double                   | 5 | SNR (FLOAT/float8 no schema)               |
| `f_cnt`     | uint32                   | 6 | Frame counter (opcional, ordenação/dedup)  |
| `event_id`  | string                   | 7 | UUIDv4 único do evento                     |

### `Rule`

| Campo          | Tipo   | # | Descrição                                        |
| -------------- | ------ | - | ------------------------------------------------ |
| `id`           | string | 1 | Identificador da regra                           |
| `sensor_field` | string | 2 | Campo do sensor (`temperature`, `ldr_value`, …)  |
| `operator`     | string | 3 | Operador (`>`, `<`, `==`, `!=`)                  |
| `threshold`    | double | 4 | Limiar da comparação                             |
| `action_type`  | string | 5 | Ação (`downlink`, `telegram`, `email`)           |

### `Violation`

| Campo          | Tipo   | # | Descrição                           |
| -------------- | ------ | - | ----------------------------------- |
| `rule_id`      | string | 1 | Regra violada                       |
| `dev_eui`      | string | 2 | Dispositivo que disparou a violação |
| `message`      | string | 3 | Descrição da violação               |
| `violation_id` | string | 4 | UUIDv4 único da violação            |

### `Ack`

| Campo   | Tipo   | # | Descrição                                     |
| ------- | ------ | - | --------------------------------------------- |
| `ok`    | bool   | 1 | `true` se a operação foi aceita               |
| `error` | string | 2 | Mensagem de erro (vazia em caso de sucesso)   |

## `proto/linx_docker_provisioner.proto`

Contrato interno entre o plano de controle e o `docker_provisioner` (servidor).
No provisionamento assíncrono, o `identity_api` valida tenant/application no
Postgres e enfileira um job; o `jobs_worker` chama `ProvisionApplication`
enviando apenas o `app_id`. No delete da aplicação, o `control_api` chama
`DeprovisionApplication` antes de remover o registro. O provisioner concentra
a política de imagem, porta, rede e variáveis de ambiente.

| RPC | Request | Response | Chamador |
| --- | ------- | -------- | -------- |
| `ProvisionApplication` | `ProvisionApplicationRequest { app_id }` | `ProvisionApplicationResponse` | `jobs_worker` |
| `DeprovisionApplication` | `DeprovisionApplicationRequest { app_id }` | `DeprovisionApplicationResponse` | `control_api` |

| Item | Valor |
| ---- | ----- |
| Serviço | `DockerProvisioner` |
| Porta | `50052` (rede interna do Compose) |
| Autenticação | metadado `authorization: Bearer <PROVISIONER_SERVICE_TOKEN>` (mín. 32 chars) |
| Response (provision) | `container_id`, `port`, `network`, `image`, `status`, `created`, `mqtt_topic` |
| Response (deprovision) | `network`, `removed`, `containers_removed` |

> `DB_PASSWORD` é gerado pelo provisioner e injetado apenas no container do
> tenant; ele não trafega no gRPC nem é retornado ao `identity_api`.

O `DeprovisionApplication` é idempotente e remove primeiro os containers da
aplicação; a rede `linx-app-<app_id>` só é removida se pertencer à mesma
aplicação e não tiver outros endpoints conectados.

## Como compilar / verificar

```bash
protoc --descriptor_set_out=/dev/null --proto_path=proto proto/linx_agent.proto
protoc --descriptor_set_out=/dev/null --proto_path=proto \
  proto/linx_docker_provisioner.proto
```

## Gerar stubs Python

Os stubs são versionados em um único lugar:
`linx_core/shared/src/linx_shared/grpc/` (pacote `linx_shared`). Nenhum
serviço mantém cópia própria; quem precisa do contrato consome
`linx_shared.grpc` via path dependency (`linx_core/shared`). Para regenerar:

```bash
bash scripts/gen_proto.sh
```

O script usa `grpc_tools.protoc` para os dois contratos e corrige os imports
absolutos gerados para relativos (`from . import <proto>_pb2`), necessário
dentro do pacote. Requer `grpcio-tools` instalado em `linx_core/shared` (dev
dependency) e grava em `linx_core/shared/src/linx_shared/grpc/`. O CI regenera
os stubs e falha se divergirem do versionado (drift gate).
