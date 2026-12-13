# jobs_worker

Worker assíncrono que consome comandos de provisionamento do RabbitMQ,
executa o handler do job e registra eventos de status. Não expõe porta HTTP.

## Transporte

| Item | Valor |
| ---- | ----- |
| Consumo | RabbitMQ (`WORKER_QUEUE`, padrão `linx.jobs.provisioning`) |
| Publicação | Outbox → RabbitMQ (exchange de eventos de job) |
| HTTP | nenhum (healthcheck via `python -c "from jobs_worker.health import check; check()"`) |

## Responsabilidades

- Consumir `JobEnvelope` da fila de provisionamento.
- Fazer *claim* durável do job no Postgres com lease (`JOB_LOCK_SECONDS`).
- Executar o handler `provision_application` (gRPC para o
  `docker_provisioner`).
- Gravar eventos de status e comandos de retry na `job_outbox`.
- Rodar o **outbox relay** que publica mensagens pendentes no RabbitMQ.
- Rodar o **reaper** que recupera jobs com lease expirado.
- Opcionalmente, eleger líder via Lease do Kubernetes para os loops
  singleton (relay/reaper).

## Fluxo

```
RabbitMQ (linx.jobs.provisioning)
        │
        ▼
   jobs_worker ──claim no Postgres──> Postgres
        │                                 ▲
        └── gRPC ProvisionApplication ────┤ docker_provisioner
                                          │
        └── JobStatusEvent → job_outbox ──┘
                    │
                    └── outbox relay ──> RabbitMQ (linx.jobs.events → linx.jobs.status)
```

O worker grava no outbox; quem persiste o estado terminal do job é o
`jobs_status_worker`.

## Máquina de estados

- `pending` — aguardando consumo ou agendado para retry.
- `running` — lease ativo (`locked_until`).
- `succeeded` — resultado gravado.
- `failed` — erro permanente ou tentativas esgotadas; mensagem vai para a DLQ.

Falhas transitórias de gRPC (`UNAVAILABLE`, `DEADLINE_EXCEEDED`,
`RESOURCE_EXHAUSTED`) são reagendadas; as demais são permanentes.

## Configuração principal

| Variável | Descrição | Default |
| -------- | --------- | ------- |
| `DATABASE_URL` | Postgres dos jobs. | — |
| `RABBITMQ_AMQP_URL` | Broker. | — |
| `WORKER_QUEUE` | Fila de comandos. | `linx.jobs.provisioning` |
| `WORKER_CONCURRENCY` / `WORKER_PREFETCH` | Threads e QoS. | `4` / `4` |
| `JOB_LOCK_SECONDS` | Duração do lease. | `60` |
| `JOB_REAPER_INTERVAL_SECONDS` | Intervalo do reaper. | `60` |
| `OUTBOX_MAX_ATTEMPTS` | Tentativas antes da quarentena da outbox. | `10` |
| `PROVISIONER_GRPC_HOST` | Destino gRPC do provisioner. | `docker_provisioner:50052` |
| `PROVISIONER_GRPC_TIMEOUT_SECONDS` | Timeout da chamada. | `10` |
| `PROVISIONER_SERVICE_TOKEN` | Token gRPC (≥ 32 chars). | obrigatório |
| `LEADER_ELECTION_ENABLED`, `LEADER_ELECTION_*` | Eleição de líder no Kubernetes. | desabilitado |

## Como rodar e testar

```bash
poetry -C services/jobs_worker install
poetry -C services/jobs_worker run python -m jobs_worker.main

# testes (exigem Postgres; RabbitMQ é fake)
poetry -C services/jobs_worker run pytest
```

## Relações com outros serviços

- **control_api**: cria o job e a linha de outbox.
- **docker_provisioner**: executa o provisionamento.
- **jobs_status_worker**: consome os eventos de status publicados.
- **Postgres/RabbitMQ**: estado durável e transporte.
