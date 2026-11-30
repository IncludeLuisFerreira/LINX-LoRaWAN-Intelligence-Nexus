# LINX Messaging — Métricas Prometheus (design)

**Issue:** #314 — `feat(messaging): métricas Prometheus de DLQ, reconexão e quarentena`
**Épico:** consolidação da mensageria (design `2026-11-27-messaging-consolidation-design.md`).
**Data:** 2026-11-27
**Status:** proposta para aprovação.

## Intenção

A entrega do épico (Fatia 6, #306) expôs contadores de DLQ/reconexão/quarentena
em **health/log**, mas não há métricas Prometheus nem alertas acionáveis. Esta
issue adiciona a camada Prometheus **específica de mensageria**: contadores de
eventos (publicado/consumido/DLQ/reconexão) e gauge de outbox, expostos via
`/metrics` nos workers de jobs, mais as regras de alerta, o dashboard Grafana e
os limiares documentados no runbook.

A profundidade de DLQ por fila vem da métrica **nativa do broker**
(`rabbitmq_prometheus`), não de um gauge duplicado na aplicação.

A issue #118 cobre métricas gerais (latência HTTP/erro/throughput) e segue
fora desta entrega.

## Por que agora

- O runbook (`docs/devops/messaging-runbook.md` §7) já lista alertas "mínimos"
  operados manualmente via health/SQL; não há gatilho automático.
- A quarentena de outbox é observável só por log + consulta SQL; o contador
  dedicado é escopo declarado desta issue (Fatia 6, §Escopo).
- Sem `/metrics`, um operador não distingue "DLQ crescendo" de "DLQ estável"
  sem olhar o management UI manualmente.

## Objetivos

1. Contadores Prometheus de eventos no domínio de jobs:
   publicado, consumido, DLQ, reconexão, quarentena de outbox + gauge de
   outbox pendente.
2. `/metrics` (ou equivalente) nos processos de jobs (`jobs_worker`,
   `jobs_status_worker`) — hoje workers sem HTTP.
3. Regras de alerta mínimas: DLQ crescendo, quarentena, broker indisponível,
   reconexões frequentes, profundidade de DLQ alta (broker).
4. Dashboard Grafana e limiares documentados no runbook.

## Não-objetivos

- Migrar MQTT/Mosquitto ou tocar no isolamento por tenant.
- Métricas gerais da API (latência/erro/throughput) — issue #118.
- Adicionar Prometheus/Alertmanager/Grafana como serviços do `docker-compose`
  principal (decisão C2: só artefatos prontos para uso).
- Alta disponibilidade do broker (#312) ou convergência k8s (#313).
- Instrumentar `telemetry_consumer` e `routing` nesta entrega (ver nota de
  escopo abaixo).

## Anti-objetivos

- Criar gauge de profundidade de DLQ duplicado na aplicação (o broker já
  expõe `rabbitmq_queue_messages`).
- Nome de métrica fora do padrão `linx_messaging_*` (sufixo `_total` para
  counters).
- Alta cardinalidade: labels de métrica devem ser limitados (sem `app_id`
  por tenant, sem routing key livre).
- Quebrar a compatibilidade de `run_consumer`/`PikaPublisher`/`relay_pending_outbox`
  para os chamadores atuais (a instrumentação é opt-in via parâmetro opcional).

## Escopo e limite

**Em:** `linx_shared.messaging` (usado pelo domínio de jobs) + `jobs_worker` +
`jobs_status_worker` + artefatos de monitoramento + runbook.

**Fora (follow-ups):** `telemetry_consumer` e `routing` não consomem/reconectam
via `linx_shared.messaging` — a telemetria tem `pika_compat.py` próprio e é
standalone; o `routing` usa só o `pika_compat` compartilhado, com reconexão no
seu próprio `RabbitPublisher`/`MqttConsumer`. Converter os contadores de
`/health` da telemetria em Prometheus é follow-up natural (depende da #316/Fatia 5).

## Restrições

- Python `>=3.12,<4.0`; `prometheus-client` (pin `>=0.22.0,<1.0.0`) como
  dependência de `linx-shared`.
- Coexistência com a #118: usar o **REGISTRY global** do `prometheus-client`
  (o `prometheus-fastapi-instrumentator` também usa o default).
- Workers sem HTTP: `prometheus_client.start_http_server` em thread daemon,
  porta via `METRICS_PORT`, default `0` (desligado) para não conflitar em dev.
- `AGENTS.md`: uma branch/PR por issue, commits em português com `(#314)`,
  `git add` explícito, sem tocar trabalho de outro agente.

## Abordagens consideradas

### Profundidade de DLQ (A)

- **A1 — plugin `rabbitmq_prometheus` no broker (escolhida).** Métrica nativa
  `rabbitmq_queue_messages{queue=~".*dlq"}`. Zero código de aplicação para
  profundidade; exige expor `:15692` e habilitar o plugin no broker.
- **A2 — exporter próprio** fazendo poll do management HTTP API
  (`GET /api/queues`). Código nosso, sem tocar no broker; mais manutenção.
- **A3 — gauge proxy** derivado de `dlq_messages_total` (perde o requisito
  "profundidade por fila"). Rejeitada.

Escolhida **A1**, mas **sem** duplicar gauge na aplicação (ajuste aprovado).

### Onde instrumentar / expor (B)

- **B1 — `prometheus-client` em `linx_shared.messaging` (escolhida).** Uma vez,
  reusado por jobs; workers sem HTTP sobem `start_http_server` em thread.
- **B2 — instrumentar por serviço** (duplica código, diverge nomes). Rejeitada.

### Stack de monitoramento (C)

- **C1** — subir Prometheus/Alertmanager/Grafana no compose (pesado).
- **C2 — só artefatos (escolhida):** `alerts.yml`, `alerts.test.yml`,
  `prometheus.example.yml`, dashboard `.json` e documentação.
- **C3** — só documentar limiares (não atende "alertas disparam"). Rejeitada.

### Prova dos alertas (D)

- **D1** — testes de unidade verificando incremento no registry (escolhido).
- **D2** — `promtool test rules` com `.test.yml` (escolhido).
- **D3** — Prometheus/Alertmanager reais no CI (pesado/flaky; fora desta entrega).

## Decisões de implementação

### Métricas da aplicação

Todas no `REGISTRY` global do `prometheus-client`. Sem label `service`: o
`job`/`instance` do scrape já desambigua processos. Labels `exchange`/`queue`
são limitados no domínio de jobs (exchanges `linx.jobs`, `linx.jobs.events`,
`linx.jobs.dlx`; filas por tipo de job).

| Nome | Tipo | Labels | Onde incrementa |
|---|---|---|---|
| `linx_messaging_messages_published_total` | Counter | `exchange` | `PikaPublisher` após confirm |
| `linx_messaging_messages_consumed_total` | Counter | `queue` | `run_consumer` após ACK |
| `linx_messaging_dlq_messages_total` | Counter | `queue` | `run_consumer.dead_letter` após DLX confirmado |
| `linx_messaging_reconnects_total` | Counter | — | path de reconexão de `run_consumer` |
| `linx_messaging_outbox_quarantined_total` | Counter | — | `relay_pending_outbox` quando `failed_at` setado |
| `linx_messaging_outbox_pending` | Gauge | — | `relay_pending_outbox` (count pendente) |

### Módulo `linx_shared.messaging.metrics`

- `class MessagingMetrics(registry=REGISTRY)` com os 6 objetos acima;
  singleton `metrics = MessagingMetrics()`.
- `start_metrics_server(port, addr="", registry=None)` → delega a
  `prometheus_client.start_http_server` (serve o REGISTRY default).
- Instrumentação é **opt-in**: `PikaPublisher(..., metrics=None)`,
  `run_consumer(..., metrics=None)`, `relay_pending_outbox(..., metrics=None)`
  usam o singleton por padrão. Testes injetam
  `MessagingMetrics(CollectorRegistry())` e leem via `get_sample_value`.

### Profundidade de DLQ (broker)

`rabbitmq_queue_messages{queue=~".*dlq"}` via plugin `rabbitmq_prometheus`.
Nenhum gauge duplicado na aplicação.

### Configuração de porta

- `METRICS_PORT` em `WorkerSettings` e `StatusWorkerSettings`:
  `metrics_port: int = 0` (**0 = desligado**). Validador `>= 0`.
- `main()` dos workers: se `metrics_port > 0`, sobe `start_metrics_server` em
  thread daemon antes de liberar os consumers.
- Documentar em `linx_core/.env.example` com recomendação `9090` (workers em
  containers separados, sem conflito).

### Regras de alerta (`infra/monitoring/prometheus/alerts.yml`)

| Regra | Expressão (resumo) | Severity |
|---|---|---|
| `LinxMessagingDlqGrowing` | `sum(increase(linx_messaging_dlq_messages_total[10m])) > 0` | warning |
| `LinxMessagingDlqDepthHigh` | `max(rabbitmq_queue_messages{queue=~".*dlq"}) > 10` | warning |
| `LinxMessagingOutboxQuarantined` | `increase(linx_messaging_outbox_quarantined_total[5m]) > 0` | critical |
| `LinxMessagingBrokerUnavailable` | `up{job="rabbitmq"} == 0` (for 1m) | critical |
| `LinxMessagingFrequentReconnects` | `rate(linx_messaging_reconnects_total[5m]) > 0.1` | warning |

Limiares são defaults documentados no runbook, ajustáveis.

### At-least-once e idempotência

`dlq_messages_total` conta DLQs do processo (at-least-once; duplicatas
cobertas pela idempotência já existente). Não confundir o counter de evento
com a profundidade do broker.

## Testes e CI

- **Unitários (D1):** `test_messaging_metrics.py` + asserts em
  `test_job_consumer.py` (DLQ/reconnect) e `test_jobs.py` (quarentena), usando
  `MessagingMetrics(CollectorRegistry())` e fakes de canal/publicador.
- **promtool (D2):** `scripts/check_alert_rules.sh` roda
  `promtool check rules` + `promtool test rules` sobre
  `alerts.yml`/`alerts.test.yml`. CI `messaging-ci.yml` instala o binário
  `promtool` (pin) e executa o script.
- Cobertura ≥ 70% por pacote mantida (`--cov-fail-under=70`).
- `black`, `isort`, `flake8`, `mypy` limpos.

## Validação final

1. `pytest` por pacote (shared/jobs_worker/jobs_status_worker) com cobertura.
2. `promtool check rules` + `promtool test rules` verdes.
3. Smoke: subir `jobs_worker` com `METRICS_PORT=9090` e ver
   `curl localhost:9090/metrics` expondo `linx_messaging_*`.

## Riscos

| Risco | Mitigação |
|---|---|
| `prometheus-client` conflita com a futura #118 | REGISTRY global único; só uma fonte de `/metrics` por processo |
| Porta de métricas colide em dev | default `0` (desligado); env `METRICS_PORT` |
| Alta cardinalidade de labels | só `exchange`/`queue` limitados; sem `app_id`/routing key |
| Gauge de outbox implica query extra por poll | count barato (`SELECT count(*)`), relay já roda a cada ~1s |
| Contadores zeram no restart | documentado no runbook (já é o caso no health) |

## O que fica para o builder (plano detalhado)

- Nome exato do arquivo de plano: `docs/superpowers/plans/2026-11-27-messaging-metrics-prometheus.md`.
- Definir a assinatura final de `MessagingMetrics` e o ponto exato de
  incremento de cada counter (após confirm/ACK).
- Decidir se o gauge `outbox_pending` usa count total de pendentes ou
  "restantes após o batch".
- Definir o pin do binário `promtool` no CI e o local exato dos artefatos
  (`infra/monitoring/...`).
- Escrever o dashboard Grafana e o `.test.yml` do promtool.
