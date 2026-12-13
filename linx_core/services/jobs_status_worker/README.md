# jobs_status_worker

Consumidor de eventos de status dos jobs assíncronos. Aplica o estado final na
tabela `jobs` do Postgres. Não expõe porta HTTP.

## Transporte

| Item | Valor |
| ---- | ----- |
| Consumo | RabbitMQ (`STATUS_QUEUE`, padrão `linx.jobs.status`) |
| HTTP | nenhum |
| Dead letter | routing key `PROVISIONING_STATUS_DEAD` (DLX configurada pela topologia compartilhada) |

## Responsabilidades

- Consumir `JobStatusEvent` da exchange `linx.jobs.events`.
- Aplicar transições de estado em `jobs` via `apply_status_event`.
- Rejeitar mensagens malformadas sem entrar em loop de redelivery.
- Declarar a topologia de status no startup.

## Fluxo

```
jobs_worker ──JobStatusEvent──> job_outbox ──relay──> RabbitMQ
                                                     │
                                                     └── linx.jobs.status
                                                              │
                                                              ▼
                                                   jobs_status_worker
                                                              │
                                                              ▼
                                                        Postgres (jobs)
```

O cliente consulta o resultado final em
`GET /api/v1/tenant/{tenant_id}/jobs/{job_id}` no `control_api`.

## Configuração principal

| Variável | Descrição | Default |
| -------- | --------- | ------- |
| `DATABASE_URL` | Postgres dos jobs. | — |
| `RABBITMQ_AMQP_URL` | Broker. | — |
| `STATUS_QUEUE` | Fila de eventos. | `linx.jobs.status` |
| `STATUS_CONCURRENCY` | Threads de consumo. | `2` |
| `STATUS_PREFETCH` | Prefetch QoS por consumidor. | `4` |

## Como rodar e testar

```bash
poetry -C services/jobs_status_worker install
poetry -C services/jobs_status_worker run python -m jobs_status_worker.main

# testes (exigem Postgres; RabbitMQ é fake)
poetry -C services/jobs_status_worker run pytest
```

## Relações com outros serviços

- **jobs_worker**: publica os eventos de status.
- **control_api**: lê o estado final exposto ao cliente.
- **Postgres**: persistência do estado do job.
