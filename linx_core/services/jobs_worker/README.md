# jobs_worker

Worker assíncrono que consome a fila de **comandos de provisionamento** do
RabbitMQ, executa o handler (chamando o `docker_provisioner` via gRPC) e grava
eventos de status na outbox. Não publica direto no broker nem escreve o status
terminal — isso fica com o relay da outbox e o `jobs_status_worker`.

- Pacote: `jobs_worker`
- Sem porta HTTP (worker). Healthcheck via `jobs_worker.health.check`.
- Fila: `linx.jobs.provisioning`

## Estrutura

```
jobs_worker/
├── Dockerfile
├── pyproject.toml
├── src/jobs_worker/
│   ├── main.py          # ciclo de consumo, relay da outbox, reaper
│   ├── config.py        # WorkerSettings
│   ├── processor.py     # claim do job, handler, eventos/comandos
│   ├── handlers/
│   │   └── provision_application.py
│   ├── reaper.py        # devolve leases expirados para retry
│   ├── runtime.py       # registry de handlers + relay da outbox
│   └── health.py
└── tests/
```

## Fluxo

1. Consome `JobEnvelope` de `linx.jobs.provisioning`.
2. Faz o **claim** do job com lease (`JOB_LOCK_SECONDS`).
3. Executa o handler; sucesso → `succeeded`, falha transitória → `pending` com
   retry (5s/30s/120s) reagendado na outbox, falha permanente/max attempts →
   `failed` + mensagem na DLQ.
4. Publica eventos em `linx.jobs.events` e atualiza a `ApplicationInstance`
   (`PENDING` → `PROVISIONING` → `RUNNING`/`ERROR`).
5. O relé da outbox publica os comandos e eventos no RabbitMQ.

O `reaper` varre leases expirados periodicamente e devolve o job para `pending`.
Suporta leader election opcional (lease K8s) para o relay/expurgo.

## Configuração

| Variável | Default | Uso |
| -------- | ------- | --- |
| `DATABASE_URL` | — | Postgres (obrigatória). |
| `RABBITMQ_AMQP_URL` | — | Broker (obrigatória; `guest:guest` rejeitado). |
| `PROVISIONER_SERVICE_TOKEN` | — | Token gRPC do provisioner (≥32 chars). |
| `PROVISIONER_GRPC_HOST` | `docker_provisioner:50052` | Destino do provisioner. |
| `WORKER_QUEUE` | `linx.jobs.provisioning` | Fila de comandos. |
| `WORKER_CONCURRENCY` / `WORKER_PREFETCH` | `4` / `4` | Consumo. |
| `JOB_LOCK_SECONDS` | `60` | Lease de um job em execução. |
| `JOB_REAPER_INTERVAL_SECONDS` | `60` | Intervalo do reaper. |
| `OUTBOX_MAX_ATTEMPTS` | `10` | Tentativas de publicação antes da quarentena. |
| `LEADER_ELECTION_*` | desligado | Eleição de líder para tarefas singulares. |

## Execução

```bash
poetry install
poetry run python -m jobs_worker.main
```

## Testes

```bash
poetry run pytest    # exige Postgres; RabbitMQ é fake nos testes
```
