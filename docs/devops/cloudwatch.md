# CloudWatch: dashboards, logs e alarmes

Este é o guia único de observabilidade do cluster K3s. Os READMEs de Terraform
e Kubernetes apontam para cá. O Terraform cria os recursos; o Fluent Bit é um
DaemonSet aplicado separadamente.

## Comece por aqui

| Dashboard | Pergunta que responde | Quando abrir |
| --- | --- | --- |
| `linx-dev-dashboard-overview` | O sistema está saudável agora? | Primeiro olhar e apresentação |
| `linx-dev-dashboard-application` | Qual serviço está com problema? | Investigar erros de aplicação |
| `linx-dev-dashboard-infrastructure` | As máquinas e o ALB estão de pé? | Suspeita de infraestrutura |

Links diretos:

```bash
terraform -chdir=infra/terraform output cloudwatch_dashboard_urls
```

> O `DashboardBody` do CloudWatch **não** fixa janela de tempo nem refresh. A
> janela é escolhida no console e o refresh é uma configuração do visualizador.
> Recomendação: 1 h na Visão Geral e 3 h em Aplicação/Infraestrutura; refresh
> manual. Não deixe o painel aberto sem necessidade: Logs Insights cobra por
> volume consultado.

## O que é coletado

O DaemonSet `fluent-bit` (namespace `linx`, arquivo
`infra/kubernetes/base/fluent-bit.yaml`) roda em todos os nós — inclusive no
control plane, por causa do toleration `operator: Exists` — e lê:

- `/var/log/containers/*.log` no host, que no k3s aponta para os logs dos pods
  em `/var/log/pods`;
- o parser CRI separa `time`, `stream` e `log`;
- um filtro `parser` com `Key_Name log` e `Parser json` promove o JSON dos
  serviços ao topo do evento. É isso que faz o campo `level` existir em
  `$.level` e alimentar os filtros de métrica do Terraform;
- linhas que não são JSON continuam sendo enviadas como texto (o parser falha,
  mas o evento não é descartado).

Os serviços Python usam `linx_shared.logging` com `LOG_FORMAT=json` e
`LOG_LEVEL=INFO` definidos no ConfigMap `linx-config`. O JSON contém
`timestamp`, `level`, `service`, `environment`, `logger`, `message`,
`request_id` e, quando aplicável, `exception`, `trace_id`, `event` e
`duration_ms`. O `RedactionFilter` mascara tokens, senhas, `api_key` e tickets
antes de enviar a linha.

| Item | Valor |
| --- | --- |
| Log Group | `/linx/dev/k3s/containers` (dev) / `/linx/prod/k3s/containers` (prod) |
| Retenção | `log_retention_days` (default **7 dias**) |
| Streams | prefixo `<nome-do-nó>-` |
| Métrica de erro total | `LINX/Application/LogErrors` |
| Métrica de erro por serviço | `LINX/Application/LogErrorsByService` (dimensão `Service`) |
| Filtro de métrica | `{ $.level = "ERROR" || $.level = "CRITICAL" }` |
| Tópico de alarmes | `linx-dev-alerts` (SNS) |

> **Ambiente:** o Terraform deriva o Log Group de `${var.environment}`
> (`/linx/<environment>/k3s/containers`) e o Fluent Bit usa `auto_create_group
> false`. O base tem default `dev`; cada overlay de deploy aplica o patch `dev`
> e os wrappers `infra/kubernetes/overlays/prod/<deploy>` aplicam `prod`. Aplique
> o kustomize do mesmo ambiente do Terraform para o agente não escrever no grupo
> errado (o `k8s-ci` valida `LOG_GROUP_NAME` em todos os overlays).
>
> **Pendência conhecida:** o Terraform usa `environment = "dev"`, enquanto o
> ConfigMap `linx-config` define `ENVIRONMENT=production` para os serviços. Os
> dashboards rotulam o ambiente de recurso como `dev`; alinhar os dois valores
> fica para uma task separada.

O Terraform **cria** o Log Group, os filtros, as métricas, o tópico SNS, os
alarmes, os dashboards e as consultas salvas. Ele **não** instala o Fluent Bit:
o agente é um DaemonSet aplicado com os manifestos. O agente autentica com o
instance profile `linx-k3s-node`, que já tem `logs:CreateLogStream`,
`logs:PutLogEvents`, `logs:DescribeLogStreams`, `logs:DescribeLogGroups` e
`cloudwatch:PutMetricData`; para a API operacional read-only a role também tem
`cloudwatch:GetMetricData` (somente essa ação de leitura). Não há access key
estática no pod; o SDK usa as credenciais do IMDSv2 do nó
(`automountServiceAccountToken: false`).

## Nomes e convenções

Recursos usam o prefixo `linx-dev-` e nomes em inglês; títulos visíveis ficam em
português. O domínio vem antes do objeto.

| Tipo | Padrão | Exemplos |
| --- | --- | --- |
| Dashboard | `linx-dev-dashboard-<domínio>` | `linx-dev-dashboard-overview`, `-application`, `-infrastructure`, `-observability` |
| Alarme | `linx-dev-<domínio>-<condição>` | `linx-dev-cpu-control-plane-high`, `linx-dev-cpu-worker-0-high`, `linx-dev-status-control-plane-failed`, `linx-dev-logs-errors-total`, `linx-dev-alb-5xx-target`, `linx-dev-alb-identity-api-unhealthy` |
| Filtro de métrica | `linx-dev-logs-<recorte>` | `linx-dev-logs-errors-total`, `linx-dev-logs-errors-by-service` |
| Consulta salva | `linx-dev-query-<intenção>` | `linx-dev-query-errors-last-hour`, `linx-dev-query-errors-by-service`, `linx-dev-query-top-error-messages`, `linx-dev-query-request-trace` |

- `master` some dos nomes visíveis; usamos `control-plane`. O recurso Terraform
  ainda se chama `aws_instance.master`.
- `worker-N` continua indexado porque é assim que o Terraform cria as
  instâncias.
- O campo `service` segue o estado do repositório. Com a PR #342 integrada, o
  control plane emite `control-api` (diretório `control_api`, antes
  `controle-api`). O `agent-bridge` foi deprecado. Como o dashboard usa
  `SEARCH`, ele mostra o que existir sem mudança no Terraform.
- A métrica antiga de erro (namespace e nome anteriores) não é mais usada.

## Dashboards

### Visão Geral

Tela de apresentação. Mostra:

- texto com ambiente, região, retenção e legenda de estados;
- status de todos os alarmes;
- total de erros na última hora;
- CPU do control plane e dos workers;
- últimos 20 erros em tabela;
- ALB 5XX e hosts unhealthy, somente quando `enable_alb = true`.

### Aplicação e Logs

Tela de investigação. Mostra:

- erros por serviço em série temporal, via `SEARCH` na métrica
  `LogErrorsByService`;
- top 10 mensagens de erro;
- total de erros;
- tabela dos 50 erros mais recentes com `request_id`.

### Infraestrutura

Tela de máquinas e ALB. Mostra:

- CPU por nó;
- `StatusCheckFailed` por instância;
- alarmes de CPU/status;
- com `enable_alb = true`: 5XX, hosts unhealthy, requisições (`Sum`) e latência
  média (`Average`), ambos por `LoadBalancer`.

Memória, disco e saúde interna do K3s **não** são coletados: não há agente
para isso.

### Cobertura do ALB

`enable_alb` é opt-in e default `false`. Nesse caso, os widgets e alarmes de
ALB não existem no body do dashboard.

Quando habilitado:

- `linx-dev-alb-5xx-target` agrega `HTTPCode_Target_5XX_Count` por LoadBalancer;
- `linx-dev-alb-identity-api-unhealthy` é focado no target group
  `aws_lb_target_group.identity_api`, o único criado hoje;
- se novos target groups forem criados, o alarme de unhealthy deve migrar para
  `for_each` por target group.

## Consultas salvas

As consultas ficam em **CloudWatch → Logs Insights → Saved queries**:

| Nome | Uso |
| --- | --- |
| `linx-dev-query-errors-last-hour` | Últimos 50 erros |
| `linx-dev-query-errors-by-service` | Contagem de erros por serviço |
| `linx-dev-query-top-error-messages` | Mensagens mais repetidas |
| `linx-dev-query-request-trace` | Rastreio por `request_id` |

Consultas para copiar:

```sql
fields @timestamp, level, service, logger, request_id, message
| filter level = "ERROR" or level = "CRITICAL"
| sort @timestamp desc
| limit 50
```

```sql
fields service
| filter level = "ERROR" or level = "CRITICAL"
| stats count(*) as erros by service
| sort erros desc
```

```sql
fields message
| filter level = "ERROR" or level = "CRITICAL"
| stats count(*) as ocorrencias by message
| sort ocorrencias desc
| limit 10
```

```sql
fields @timestamp, level, service, logger, request_id, message, exception
| filter request_id = "SUBSTITUA_PELO_ID"
| sort @timestamp asc
```

Linhas sem JSON aparecem em `@message` e não têm `level`/`service`; use
`parse @message` ou filtros de texto nesses casos.

## Alarmes e SNS

Liste os alarmes:

```bash
aws cloudwatch describe-alarms --region us-east-2 \
  --alarm-name-prefix "linx-dev-" \
  --query 'MetricAlarms[].{Name:AlarmName,State:StateValue,Metric:MetricName,Threshold:Threshold}' \
  --output table
```

| Alarme | Métrica / condição |
| --- | --- |
| `linx-dev-cpu-control-plane-high` | `CPUUtilization > cpu_alarm_threshold` (2 avaliações de 300s) |
| `linx-dev-cpu-worker-N-high` | idem, por worker |
| `linx-dev-status-control-plane-failed` | `StatusCheckFailed >= 1` em 60s |
| `linx-dev-status-worker-N-failed` | idem, por worker |
| `linx-dev-logs-errors-total` | `LINX/Application/LogErrors >= 5` em 5 minutos (`notBreaching` sem dados) |
| `linx-dev-alb-5xx-target` | `HTTPCode_Target_5XX_Count >= 5` (só com `enable_alb`) |
| `linx-dev-alb-identity-api-unhealthy` | `UnHealthyHostCount >= 1` no target group `identity_api` (só com `enable_alb`) |

Todos publicam no tópico SNS `linx-dev-alerts`. A subscription de e-mail é
opcional (`alert_email`) e **só entrega depois da confirmação** no e-mail
enviado pela AWS.

## Teste rápido de ponta a ponta

Gere um log `ERROR` em JSON a partir de um pod temporário:

```bash
kubectl -n linx run cloudwatch-log-test \
  --rm -it --restart=Never --image=busybox:1.36 -- \
  sh -c 'echo "{\"level\":\"ERROR\",\"service\":\"log-test\",\"message\":\"teste cloudwatch\"}"'
```

O Fluent Bit faz flush a cada 5 segundos. Confira:

```bash
# 1. o agente está lendo/enviando?
kubectl -n linx logs ds/fluent-bit --tail=50

# 2. o stream do nó apareceu?
aws logs describe-log-streams \
  --region us-east-2 \
  --log-group-name /linx/dev/k3s/containers \
  --order-by LastEventTime --descending --max-items 5

# 3. o evento chegou?
aws logs filter-log-events \
  --region us-east-2 \
  --log-group-name /linx/dev/k3s/containers \
  --filter-pattern '{ $.service = "log-test" }' \
  --query 'events[].message' --output text
```

As métricas de log podem levar alguns minutos para aparecer. O limiar do
alarme é **5 logs** de erro em 5 minutos; um único evento de teste não dispara
o alarme, apenas prova a coleta e o filtro.

## Demonstração para o orientador

### Passo 0 — confirmar o SNS (se a demo incluir e-mail real)

```bash
TOPIC_ARN=$(terraform -chdir=infra/terraform output -raw sns_alerts_topic_arn)

aws sns list-subscriptions-by-topic \
  --topic-arn "$TOPIC_ARN" --region us-east-2 \
  --query 'Subscriptions[].{Protocol:Protocol,Endpoint:Endpoint,Status:SubscriptionArn}'

aws sns publish \
  --topic-arn "$TOPIC_ARN" --region us-east-2 \
  --message "Teste de notificação do LINX CloudWatch"
```

Se a subscription aparecer como `PendingConfirmation`, confirme no e-mail da
AWS antes da apresentação. Sem confirmação, o alarme muda no console, mas
**nenhum e-mail é entregue**.

### Roteiro

1. Abrir `linx-dev-dashboard-overview` e explicar os estados OK, ALARM e
   INSUFFICIENT_DATA. Manter refresh manual: cada carga executa consultas
   Logs Insights e gera custo.
2. Mostrar CPU e alarmes; destacar que o cluster está saudável.
3. Gerar 6 logs de erro:
   ```bash
   kubectl -n linx run cloudwatch-demo \
     --rm -it --restart=Never --image=busybox:1.36 -- \
     sh -c 'for i in 1 2 3 4 5 6; do echo "{\"level\":\"ERROR\",\"service\":\"demo\",\"message\":\"erro de demonstração $i\"}"; done'
   ```
4. Voltar à Visão Geral: o widget de erros sobe e o alarme muda para ALARM
   após o período de avaliação (até 5 minutos).
5. Abrir `linx-dev-dashboard-application`: mostrar erros por serviço, tabela de
   erros e uma consulta salva filtrando `service = "demo"`.
6. Abrir `linx-dev-dashboard-infrastructure`: mostrar CPU e status checks.
7. Fechar explicando retenção, custo e o que não é coletado.

A demo padrão roda com `enable_alb = false` e não valida ALB. Se o ambiente
estiver com ALB habilitado, mostrar a seção de ALB como bônus.

## Ordem de aplicação e janela do Log Group

> **Atenção:** o `terraform apply` destrói o Log Group antigo
> `/linx/k3s/containers` e **todo o histórico de 7 dias** nele. Se precisar
> preservar os logs, exporte antes para S3:
>
> ```bash
> aws logs create-export-task \
>   --region us-east-2 \
>   --log-group-name /linx/k3s/containers \
>   --from "$(date -u -d '7 days ago' +%s)000" \
>   --to "$(date -u +%s)000" \
>   --destination <bucket-s3> \
>   --destination-prefix cloudwatch-export/linx
> ```
>
> A exportação exige um bucket S3 na mesma região e permissões
> `logs:CreateExportTask`/`s3:PutObject`.

1. `terraform apply` cria o Log Group novo e destrói o antigo no mesmo apply
   (`create_before_destroy`). Ele **não** redireciona o Fluent Bit.
2. Aplique **somente** o manifesto do Fluent Bit e acompanhe o rollout:
   ```bash
   kubectl apply -f infra/kubernetes/base/fluent-bit.yaml
   kubectl -n linx rollout status ds/fluent-bit
   ```
   Não use `kubectl apply -k infra/kubernetes` nesta etapa: o kustomize aplica
   todos os workloads e esta entrega só precisa do Fluent Bit. Em prod, aplique
   o patch de prod (`kubectl kustomize infra/kubernetes/overlays/prod/<deploy>`
   ou `kubectl apply -k infra/kubernetes/overlays/prod/<deploy>`).
3. Gere um log de teste e confirme que ele chega em
   `/linx/dev/k3s/containers`.

A janela sem coleta no grupo novo vai do fim do `terraform apply` até o rollout
concluir. Nesse intervalo o agente ainda aponta para o grupo antigo, que já foi
destruído; eventos podem ser perdidos ou ficar no buffer local. Faça os passos
1 e 2 na mesma janela de manutenção.

Para perda zero, use a migração em duas fases: mantenha o grupo antigo no
Terraform, crie o novo, troque o Fluent Bit, valide e só então remova o antigo.

## Verificação

```bash
cd infra/terraform
terraform fmt -check -recursive
terraform init -backend=false
terraform validate
terraform test
# plan local (com credenciais do profile):
terraform init -backend-config=environments/dev.backend.hcl
terraform plan -var-file=terraform.tfvars

aws cloudwatch list-dashboards --region us-east-2 \
  --dashboard-name-prefix linx-dev-dashboard-

aws cloudwatch get-dashboard --region us-east-2 \
  --dashboard-name linx-dev-dashboard-overview

aws logs describe-query-definitions --region us-east-2 \
  --query-definition-name-prefix linx-dev-query-

aws logs describe-log-groups --region us-east-2 \
  --log-group-name-prefix /linx/dev/k3s/containers
```

## Troubleshooting

| Sintoma | Verificação / causa provável |
| --- | --- |
| `ResourceNotFoundException` no `aws logs tail` | Log Group não existe: rode `terraform apply` antes de aplicar o DaemonSet. O output `cloudwatch_log_group_name` deve ser `/linx/dev/k3s/containers`. |
| Log Group existe, mas sem streams | Fluent Bit não está rodando (`kubectl -n linx get ds fluent-bit`), imagem não puxou ou o ConfigMap não montou. Veja `kubectl -n linx describe ds fluent-bit`. |
| `AccessDenied`/`InvalidClientTokenId` nos logs do Fluent Bit | Instance profile ausente no nó ou IMDS bloqueado. Confirme a role e o IMDSv2 e reinicie: `kubectl -n linx rollout restart ds/fluent-bit`. |
| `level` não aparece no topo do JSON | O container não emite JSON (`LOG_FORMAT=json` no `linx-config`) ou o parser não está parseando. |
| Linhas de stack trace quebradas | O Fluent Bit não junta multiline. Os logs JSON já trazem o traceback em `exception`; logs texto viram um evento por linha. |
| Dashboard sem dados | Confirme a janela no console, o período do widget e se o Log Group novo está recebendo eventos. Widgets de ALB só existem com `enable_alb = true`. |
| Métrica por serviço vazia | O log não tem o campo `service`; o erro ainda conta no total. O dashboard mostra qualquer serviço novo automaticamente. |
| Alarme de erro não dispara | O limiar é 5 erros em 5 minutos. Um ou dois eventos não bastam. |
| E-mail do SNS não chega | Subscription em `PendingConfirmation`; confirme no e-mail da AWS. O estado do alarme muda no console mesmo sem entrega. |

## Métricas EMF e SLO operacional por tenant (#455)

Além dos logs/erros e alarmes de infraestrutura, os serviços emitem métricas
operacionais no formato **CloudWatch Embedded Metric Format (EMF)** pelo
stdout (JSON com bloco `_aws`). O Fluent Bit coleta as linhas e o CloudWatch
Logs extrai as métricas no namespace `LINX/Application`; os serviços **não**
precisam de `cloudwatch:PutMetricData` para isso.

### Contrato de dimensões (obrigatório)

- Dimensões permitidas: **somente** `Service`, `TenantId` e `AppId`.
- Proibido usar em dimensões: device, `dev_eui`/EUI, webhook, delivery,
  connection, queue, URL, erro ou mensagem (cardinalidade/PII).
- `TenantId`/`AppId` vêm sempre do contexto confiável (config do serviço,
  path autenticado validado por `ensure_tenant_access` e banco). Nunca vêm de
  query string ou body do cliente; a API rejeita esses parâmetros com `422`.
- O helper compartilhado `linx_shared.observability.emf` valida nomes/valores
  e publica também um **agregado sem tenant/app** (`Dimensions = ["Service"]`).
  Isso é necessário porque um alarme com dimensão `TenantId` **não dispara**
  ao avaliar somente `Service`; alarmes públicos usam o agregado sem tenant
  ou metric math/SEARCH no dashboard operacional.

### Catálogo de métricas (`LINX/Application`)

| Serviço emissor | Métricas | Unidade / uso |
| --- | --- | --- |
| `telemetry-consumer` | `IngestProcessed`, `IngestFailed`, `IngestDeadLettered`, `IngestRejected`, `IngestRetries`, `IngestLatency` | contadores; latência em ms (wall clock do handler, sem timestamp por mensagem) |
| `routing` | `RoutingConsumed`, `RoutingPublished`, `RoutingFailed`, `RoutingRejected`, `RoutingLatency` | contadores; latência em ms |
| `telemetry-edge` | `EdgeConsumed`, `EdgeRejected`, `EdgeCrossTenantDropped`, `EdgeLatency`, `StreamPublished`, `StreamEventsSent`, `StreamGaps`, `StreamConnectionsOpened`, `StreamConnectionsClosed`, `StreamActiveConnections`, `WebhookDelivered`, `WebhookFailed`, `WebhookDeadLettered`, `WebhookRetryScheduled`, `WebhookLatency`, `WebhookQueueEnqueued`, `WebhookQueueTrimmed` | contadores; latência em ms; stream/SSE/webhooks |
| `control-api` | `QueueDepth`, `QueueLag`, `QueueReady`, `QueueUnacked` | filas RabbitMQ do tenant via Management API |

### Filas/lag (RabbitMQ Management API)

A rota read-only `GET /api/v1/tenant/{tenant_id}/observability/queues` consulta
a Management API do RabbitMQ (`GET /api/queues/{vhost}`), mapeia apenas as
filas `linx.telemetry.<app_id>` (+ `.canonical`, `.edge`, `.dlq`) dos apps do
tenant autenticado e devolve depth/lag:

- `depth = messages` (ready + unacked);
- `lag = messages_ready` (mensagens aguardando consumo);
- `unacknowledged = messages_unacknowledged`.

O Redis é usado apenas pela fila de webhooks; idade/age só seria consultada no
Redis se necessária — **não** há medição de timestamp por mensagem. Filas de
outros tenants são filtradas antes de qualquer resposta/métrica e nunca viram
dimensão (as métricas EMF agregam por `AppId`/`TenantId`).

Além da rota sob demanda, o `lifespan` do `control_api` sobe um coletor
periódico (`QueueMetricsCollector`) que amostra as filas de todos os tenants a
cada `OBSERVABILITY_QUEUE_SAMPLING_INTERVAL_SECONDS` (default 60 s; ligado por
`OBSERVABILITY_QUEUE_SAMPLING_ENABLED`, default `true`). Assim `QueueDepth` e
`QueueLag` continuam sendo emitidos sem depender de alguém chamar
`GET .../queues`, mantendo o alarme de lag ativo. Falhas da Management API são
logadas como warning sem derrubar o serviço.

### SLO e visão read-only

SLO é **operacional** (alarmes + visão filtrável read-only); notificação ao
cliente e frontend ficam fora desta entrega. Endpoints do `control_api`:

| Rota | Uso |
| --- | --- |
| `GET /api/v1/tenant/{tenant_id}/observability/slo` | SLOs operacionais (`window_minutes`, `period_seconds`, filtro opcional `service`) |
| `GET /api/v1/tenant/{tenant_id}/observability/metrics` | série de uma métrica do catálogo (`metric`, `service`, janela/período) |
| `GET /api/v1/tenant/{tenant_id}/observability/queues` | depth/lag das filas do tenant via Management API |

SLOs cobertos: taxa de sucesso/DLQ de ingestão, latência de ingestão, sucesso
e DLQ de roteamento/edge/webhook, gaps de SSE, `queue_lag_max` (lag máximo das
filas RabbitMQ do tenant, alvo `<= 1000`) e `http_5xx_rate` (taxa de 5XX no ALB
via `SEARCH` no namespace `AWS/ApplicationELB`, métrica global de
infraestrutura; alvo `<= 1%`).

Isolamento: o tenant é validado antes de qualquer chamada ao CloudWatch ou
RabbitMQ (`404` tenant inexistente; `403`/`401` conforme `ensure_tenant_access`
e autenticação). A resposta não expõe dimensões brutas nem séries de outro
tenant. O `control_api` consulta `cloudwatch:GetMetricData` com SigV4
(credenciais do instance profile do nó via IMDSv2); a role `linx-k3s-node`
recebeu **apenas** `cloudwatch:GetMetricData` para leitura (o Terraform cria
alarmes/dashboards; a API não descreve alarmes nem lista métricas).

### Dashboard e alarmes

- Dashboard: `linx-dev-dashboard-observability` (também no output
  `cloudwatch_dashboard_urls.observability`) com ingestão, roteamento, edge,
  stream/SSE, webhooks, filas e séries `SEARCH` filtráveis por
  `Service`/`TenantId`/`AppId`.
- Alarmes novos (todos no agregado `Dimensions = { Service = ... }`, sem
  `TenantId`): `linx-dev-observability-ingest-failed`,
  `-ingest-dlq`, `-ingest-latency-p95` (estatística estendida `p95`),
  `-routing-failed`, `-webhook-failed`, `-webhook-dlq`, `-stream-gaps`,
  `-queue-lag`. O alarme de 5XX do ALB continua sendo
  `linx-dev-alb-5xx-target` (quando `enable_alb = true`), complementado pelo
  SLO `http_5xx_rate`. O dashboard de observabilidade exibe média e P95 de
  `IngestLatency`.
- O parser JSON do Fluent Bit usa `Reserve_Data On` para preservar o bloco
  `_aws` no topo do evento (validado por
  `scripts/tests/test_observability_config.py`). Sem isso o CloudWatch não
  extrai as métricas EMF.

### Smoke local (sem AWS)

```bash
# 1) schema EMF: dimensões fixas, agregado sem tenant, sem PII
PYTHONPATH=linx_core/shared/src poetry -C linx_core/shared run pytest tests/test_emf.py

# 2) API/observabilidade: auth, filtro, cross-tenant antes do CloudWatch
poetry -C linx_core/services/control_api run pytest tests/test_observability.py

# 3) serviços emissores
poetry -C client/services/telemetry_consumer run pytest tests/test_observability.py
poetry -C client/services/telemetry_edge run pytest tests/test_observability.py
poetry -C middleware/services/routing run pytest tests/test_observability.py

# 4) Terraform (mocks, sem credenciais) e config Fluent Bit/IAM
terraform -chdir=infra/terraform test -no-color
python3 -m unittest scripts/tests/test_observability_config.py -v
```

## Segurança e custos

- O pod do Fluent Bit não fala com a API do Kubernetes e não monta token de
  ServiceAccount.
- O bucket/state do Terraform contém segredos, mas o Log Group não: ainda
  assim, evite logar payloads de dispositivos, tickets ou tokens.
- A retenção default é de 7 dias. Aumente `log_retention_days` se precisar de
  histórico maior; isso aumenta o custo de armazenamento.
- 3 dashboards ficam dentro do limite gratuito por conta/região.
- Logs Insights cobra por volume consultado. Use janelas curtas e refresh
  manual; o Terraform não consegue impor isso.
- O tráfego do Fluent Bit para o CloudWatch sai pelo IGW (não há NAT/VPC
  endpoint) e é cobrado como transferência de dados de saída.
- Métricas customizadas: `LogErrors` é 1 métrica; `LogErrorsByService` cria uma
  série por serviço. Se o número de serviços crescer muito, revise o custo.
