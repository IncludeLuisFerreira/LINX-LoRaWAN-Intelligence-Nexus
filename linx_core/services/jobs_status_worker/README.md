# jobs_status_worker

Consumidor de **eventos de status** dos jobs assíncronos. Lê a fila
`linx.jobs.status` (alimentada pela exchange `linx.jobs.events`) e aplica o
estado final na tabela `jobs` do Postgres. Fecha o caminho do provisionamento
assíncrono iniciado pelo `control_api`.

- Pacote: `jobs_status_worker`
- Sem porta HTTP (worker). Healthcheck via `jobs_status_worker.health.check`.
- Fila: `linx.jobs.status`

## Estrutura

```
jobs_status_worker/
├── Dockerfile
├── pyproject.toml
├── src/jobs_status_worker/
│   ├── main.py     # loop de consumo
│   ├── config.py   # StatusWorkerSettings
│   ├── status.py   # StatusProcessor → apply_status_event
│   └── health.py
└── tests/
```

## Fluxo

1. Consome `JobStatusEvent` de `linx.jobs.status`.
2. `StatusProcessor.process` aplica o evento em `jobs` (via
   `linx_shared.jobs.repository.apply_status_event`).
3. Commit por mensagem; mensagens inválidas vão para a DLQ.

## Configuração

| Variável | Default | Uso |
| -------- | ------- | --- |
| `DATABASE_URL` | — | Postgres (obrigatória). |
| `RABBITMQ_AMQP_URL` | — | Broker (obrigatória). |
| `STATUS_QUEUE` | `linx.jobs.status` | Fila de eventos. |
| `STATUS_CONCURRENCY` / `STATUS_PREFETCH` | `2` / `4` | Consumo. |

## Execução

```bash
poetry install
poetry run python -m jobs_status_worker.main
```

## Testes

```bash
poetry run pytest    # exige Postgres; RabbitMQ é fake nos testes
```
