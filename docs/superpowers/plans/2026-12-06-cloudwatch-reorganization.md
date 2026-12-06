# CloudWatch Reorganization Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Reorganizar o CloudWatch em três dashboards por domínio, nomes previsíveis, consultas Logs Insights salvas e documentação única.

**Architecture:** O Terraform passa a criar Log Group com ambiente no caminho, dois filtros de métrica (`LogErrors` e `LogErrorsByService`), alarmes renomeados, três dashboards e quatro consultas salvas. O Fluent Bit aponta para o Log Group novo. A documentação de CloudWatch vira fonte única; os READMEs e a entrega apenas apontam para ela.

**Tech Stack:** Terraform 1.17, AWS provider `~> 6.0`, CloudWatch (Logs, Metrics, Dashboards, Logs Insights), K3s, Fluent Bit, AWS CLI.

**Spec:** `docs/superpowers/specs/2026-12-06-cloudwatch-reorganization-design.md`

## Global Constraints

- Região única: `us-east-2`; não criar recursos regionais em outra região.
- Prefixo de recurso: `linx-dev-` (via `local.name_prefix`).
- Exatamente 3 dashboards: `linx-dev-dashboard-overview`, `-application`, `-infrastructure`.
- Log Group: `/linx/dev/k3s/containers`; retenção existente (`log_retention_days`, default 7).
- Namespace/métrica: `LINX/Application` + `LogErrors` / `LogErrorsByService`.
- Dashboards, títulos e textos em português; nomes de recursos em inglês.
- `master` não aparece em nomes visíveis; usar `control-plane`.
- Nenhum recurso criado ou alterado manualmente no console.
- Não instalar Prometheus, Grafana, Loki ou agente de métricas.
- Não renomear recursos internos do Terraform (`aws_instance.master` permanece).
- `git add` sempre explícito, arquivo por arquivo; nunca `git add .`/`-A`.
- O `.gitignore` já tem alteração de outro agente: não stagear, não reverter.
- A PR #342 já está integrada ao `develop`; o estado atual emite
  `control-api`/`control_api`. O dashboard descobre o campo `service` em tempo
  de execução e não depende de uma lista fixa.
- O rollout do Fluent Bit usa `kubectl apply -f infra/kubernetes/base/fluent-bit.yaml`,
  não `kubectl apply -k infra/kubernetes`, para não reaplicar outros workloads.
- `DashboardBody` não controla refresh nem janela relativa; a documentação
  recomenda 1 h/3 h e refresh manual, mas isso é configuração do visualizador.
- `enable_alb` permanece `false` por default; a demo padrão não valida ALB.

## Review Focus

- **Dashboard JSON inválido:** um widget com schema errado faz o dashboard inteiro falhar. Deve ser pego por `terraform validate` + `get-dashboard` após o apply.
- **Fluent Bit no grupo antigo:** após o `terraform apply`, o DaemonSet ainda aponta para `/linx/k3s/containers`; sem rollout imediato não há logs no grupo novo. Deve ser pego pelo teste de evento marcador.
- **ARN de alarme faltando:** o widget de alarmes precisa listar todos os alarmes, inclusive workers e ALB condicional. Deve ser pego por `describe-alarms` e leitura do JSON do dashboard.
- **ALB desabilitado com widgets de ALB:** `enable_alb = false` não pode gerar widgets vazios. Deve ser pego por `get-dashboard` sem `AWS/ApplicationELB`.
- **Cardinalidade de `service`:** um valor dinâmico (tenant, request id) explode a métrica. Deve ser pego por um evento com `service` fixo e outro sem `service`.

## Commit map

| Commit | Arquivos principais | Conteúdo |
| --- | --- | --- |
| 1 | `docs/superpowers/specs/...`, `docs/superpowers/plans/...` | Design e plano |
| 2 | `infra/terraform/observability.tf` | Log Group, filtros e alarmes |
| 3 | `infra/terraform/observability.tf`, `infra/terraform/outputs.tf`, `infra/terraform/tests/` | Dashboards, consultas, outputs e teste mockado |
| 4 | `infra/kubernetes/base/fluent-bit.yaml` | Novo `LOG_GROUP_NAME` |
| 5 | `docs/devops/cloudwatch.md` | Fonte única |
| 6 | `infra/terraform/README.md`, `infra/kubernetes/README.md`, `docs/entrega-4.md`, `PROGRESS.md` | Referências |

---

### Task 0: Criar a issue e confirmar o território

**Files:**
- Nenhum arquivo alterado.

**Interfaces:**
- Produces: número da issue usado em todos os commits e no PR.

- [ ] **Step 1: Confirmar branch e estado**

Run:
```bash
git branch --show-current
git status --short
git fetch origin
git log HEAD..origin/develop --oneline
```

Expected: branch `feat/melhorias-no-cloudwatch`; `HEAD..origin/develop` vazio. Se houver
outra branch, parar e pedir orientação. `.gitignore` modificado não é seu: não
stagear.

- [ ] **Step 2: Criar a issue**

Run:
```bash
gh issue create \
  --title "feat(observability): reorganizar CloudWatch em dashboards por domínio" \
  --body "Implementa o design em docs/superpowers/specs/2026-12-06-cloudwatch-reorganization-design.md: 3 dashboards, nomes padronizados, consultas salvas e documentação única." \
  --label observabilidade --label devops
```

Expected: URL da issue. Guardar o número como `ISSUE`.

- [ ] **Step 3: Registrar o número**

Run:
```bash
ISSUE=<numero>
echo "$ISSUE"
```

Expected: número inteiro. Todos os commits seguintes usam `(#$ISSUE)`.

- [ ] **Step 4: Commitar o design e o plano**

```bash
git add docs/superpowers/specs/2026-12-06-cloudwatch-reorganization-design.md
git add docs/superpowers/plans/2026-12-06-cloudwatch-reorganization.md
git commit -m "docs(observability): adiciona design e plano do CloudWatch (#$ISSUE)"
```

Expected: os dois documentos entram no histórico; `.gitignore` continua fora do
stage.

---

### Task 1: Terraform — Log Group, filtros e alarmes

**Files:**
- Modify: `infra/terraform/observability.tf` (recursos de log group, filtros e alarmes)

**Interfaces:**
- Consumes: `local.name_prefix`, `var.environment`, `var.aws_region`, `var.node_count`, `var.enable_alb`, `var.cpu_alarm_threshold`.
- Produces: `aws_cloudwatch_log_group.k3s` com nome `/linx/dev/k3s/containers`; `aws_cloudwatch_log_metric_filter.errors_total` e `.errors_by_service`; alarmes com os nomes da seção 7 do spec.

- [ ] **Step 1: Alterar o Log Group**

Em `infra/terraform/observability.tf`, trocar:

```hcl
resource "aws_cloudwatch_log_group" "k3s" {
  name              = "/linx/k3s/containers"
  retention_in_days = var.log_retention_days
```

por:

```hcl
resource "aws_cloudwatch_log_group" "k3s" {
  name              = "/linx/${var.environment}/k3s/containers"
  retention_in_days = var.log_retention_days

  lifecycle {
    create_before_destroy = true
  }
```

- [ ] **Step 2: Renomear e dividir o filtro de métrica**

Substituir `aws_cloudwatch_log_metric_filter.errors` por dois recursos:

```hcl
resource "aws_cloudwatch_log_metric_filter" "errors_total" {
  name           = "${local.name_prefix}-logs-errors-total"
  log_group_name = aws_cloudwatch_log_group.k3s.name
  pattern        = "{ $.level = \"ERROR\" || $.level = \"CRITICAL\" }"

  metric_transformation {
    name          = "LogErrors"
    namespace     = "LINX/Application"
    value         = "1"
    default_value = "0"
    unit          = "Count"
  }
}

resource "aws_cloudwatch_log_metric_filter" "errors_by_service" {
  name           = "${local.name_prefix}-logs-errors-by-service"
  log_group_name = aws_cloudwatch_log_group.k3s.name
  pattern        = "{ $.level = \"ERROR\" || $.level = \"CRITICAL\" }"

  metric_transformation {
    name       = "LogErrorsByService"
    namespace  = "LINX/Application"
    value      = "1"
    unit       = "Count"
    dimensions = { Service = "$.service" }
  }
}
```

Não definir `default_value` no filtro por serviço: sem `service` não há dimensão
para publicar; o total continua contando pelo filtro `errors_total`.

- [ ] **Step 3: Renomear os alarmes e padronizar ações**

Aplicar os nomes e ajustes abaixo, mantendo os endereços Terraform atuais
(`master_cpu`, `worker_cpu`, `master_status_check`, `worker_status_check`,
`log_errors`, `alb_target_5xx`, `alb_unhealthy_hosts`):

| Endereço Terraform | `alarm_name` novo |
| --- | --- |
| `master_cpu` | `${local.name_prefix}-cpu-control-plane-high` |
| `worker_cpu` | `${local.name_prefix}-cpu-worker-${count.index}-high` |
| `master_status_check` | `${local.name_prefix}-status-control-plane-failed` |
| `worker_status_check` | `${local.name_prefix}-status-worker-${count.index}-failed` |
| `log_errors` | `${local.name_prefix}-logs-errors-total` |
| `alb_target_5xx` | `${local.name_prefix}-alb-5xx-target` |
| `alb_unhealthy_hosts` | `${local.name_prefix}-alb-identity-api-unhealthy` |

Em todos os alarmes:

- adicionar `ok_actions = [aws_sns_topic.alerts.arn]` quando ainda não existir;
- `treat_missing_data = "notBreaching"` em `log_errors`, `alb_target_5xx` e
  `alb_unhealthy_hosts`;
- `treat_missing_data = "missing"` explícito em CPU e status check;
- descrições em português citando o dashboard correspondente;
- o alarme `log_errors` passa a usar:
  ```hcl
  namespace   = "LINX/Application"
  metric_name = "LogErrors"
  ```

O alarme `alb_unhealthy_hosts` mantém as dimensões
`LoadBalancer = aws_lb.this[0].arn_suffix` e
`TargetGroup = aws_lb_target_group.identity_api[0].arn_suffix`. Não criar
`for_each` de target groups nesta entrega.

- [ ] **Step 4: Validar sintaxe e plano**

Run:
```bash
terraform -chdir=infra/terraform fmt
terraform -chdir=infra/terraform validate
terraform -chdir=infra/terraform plan -no-color | tee /tmp/opencode/tf-plan-task1.txt
```

Expected: `validate` sem erros. No plano, conferir:
- `aws_cloudwatch_log_group.k3s` com `name` novo e substituição;
- dois `aws_cloudwatch_log_metric_filter`;
- alarmes com `name` novo (recriação).

- [ ] **Step 5: Commit**

```bash
git add infra/terraform/observability.tf
git commit -m "refactor(observability): padroniza nomes e métricas do CloudWatch (#$ISSUE)"
```

Expected: commit criado; `git status --short` não mostra arquivos de outro
agente.

---

### Task 2: Terraform — dashboards, consultas e outputs

**Files:**
- Modify: `infra/terraform/observability.tf` (locals, dashboards e query definitions)
- Modify: `infra/terraform/outputs.tf` (URLs dos dashboards e nomes das consultas)
- Create: `infra/terraform/tests/cloudwatch.tftest.hcl` (mock provider, `enable_alb` false/true)

**Interfaces:**
- Consumes: alarmes e Log Group da Task 1; `aws_lb.this[0]`, `aws_lb_target_group.identity_api[0]`, `aws_instance.master`, `aws_instance.worker`.
- Produces: `aws_cloudwatch_dashboard.overview`, `.application`, `.infrastructure`; `aws_cloudwatch_query_definition.errors_last_hour`, `.errors_by_service`, `.top_error_messages`, `.request_trace`; outputs `cloudwatch_dashboard_urls` e `cloudwatch_query_names`.

- [ ] **Step 1: Adicionar o `locals` dos widgets**

Adicionar ao final de `infra/terraform/observability.tf`. O esqueleto abaixo é a
forma final esperada; completar os widgets de aplicação e infraestrutura
seguindo o mesmo padrão.

```hcl
locals {
  log_group_name = "/linx/${var.environment}/k3s/containers"

  worker_alarm_arns = flatten([
    for i in range(var.node_count) : [
      aws_cloudwatch_metric_alarm.worker_cpu[i].arn,
      aws_cloudwatch_metric_alarm.worker_status_check[i].arn,
    ]
  ])

  all_alarm_arns = concat(
    [
      aws_cloudwatch_metric_alarm.master_cpu.arn,
      aws_cloudwatch_metric_alarm.master_status_check.arn,
      aws_cloudwatch_metric_alarm.log_errors.arn,
    ],
    local.worker_alarm_arns,
    var.enable_alb ? [
      aws_cloudwatch_metric_alarm.alb_target_5xx[0].arn,
      aws_cloudwatch_metric_alarm.alb_unhealthy_hosts[0].arn,
    ] : []
  )

  cpu_metrics = concat(
    [["AWS/EC2", "CPUUtilization", "InstanceId", aws_instance.master.id, { label = "Control plane" }]],
    [
      for i in range(var.node_count) : [
        "AWS/EC2",
        "CPUUtilization",
        "InstanceId",
        aws_instance.worker[i].id,
        { label = "Worker ${i}" },
      ]
    ]
  )

  status_metrics = concat(
    [["AWS/EC2", "StatusCheckFailed", "InstanceId", aws_instance.master.id, { label = "Control plane" }]],
    [
      for i in range(var.node_count) : [
        "AWS/EC2",
        "StatusCheckFailed",
        "InstanceId",
        aws_instance.worker[i].id,
        { label = "Worker ${i}" },
      ]
    ]
  )

  overview_widgets = concat(
    [
      {
        type   = "text"
        x      = 0
        y      = 0
        width  = 24
        height = 3
        properties = {
          markdown = "# LINX — Visão Geral\nAmbiente **dev** · região `us-east-2` · retenção de logs: ${var.log_retention_days} dias.\n\n**Verde** = OK · **vermelho** = alarme · **cinza** = sem dados.\n\nSelecione a janela de 1 h e refresh manual no console; o dashboard não fixa esses valores."
        }
      },
      {
        type   = "alarm"
        x      = 0
        y      = 3
        width  = 12
        height = 6
        properties = {
          title  = "Alarmes"
          alarms = local.all_alarm_arns
          sortBy = "stateUpdatedTimestamp"
          states = ["ALARM", "INSUFFICIENT_DATA", "OK"]
        }
      },
      {
        type   = "metric"
        x      = 12
        y      = 3
        width  = 12
        height = 6
        properties = {
          title     = "Erros de log (última hora)"
          view      = "singleValue"
          region    = var.aws_region
          stat      = "Sum"
          period    = 3600
          sparkline = true
          metrics   = [["LINX/Application", "LogErrors", { label = "Erros" }]]
        }
      },
      {
        type   = "metric"
        x      = 0
        y      = 9
        width  = 12
        height = 6
        properties = {
          title   = "CPU por nó"
          view    = "timeSeries"
          region  = var.aws_region
          stat    = "Average"
          period  = 300
          metrics = local.cpu_metrics
        }
      },
      {
        type   = "log"
        x      = 12
        y      = 9
        width  = 12
        height = 6
        properties = {
          title  = "Últimos erros"
          region = var.aws_region
          query  = "SOURCE '${local.log_group_name}' | fields @timestamp, level, service, request_id, message | filter level = \"ERROR\" or level = \"CRITICAL\" | sort @timestamp desc | limit 20"
          view   = "table"
        }
      },
    ],
    var.enable_alb ? [
      {
        type   = "metric"
        x      = 0
        y      = 15
        width  = 12
        height = 6
        properties = {
          title   = "ALB 5XX (última hora)"
          view    = "singleValue"
          region  = var.aws_region
          stat    = "Sum"
          period  = 3600
          metrics = [["AWS/ApplicationELB", "HTTPCode_Target_5XX_Count", "LoadBalancer", aws_lb.this[0].arn_suffix, { label = "5XX" }]]
        }
      },
      {
        type   = "metric"
        x      = 12
        y      = 15
        width  = 12
        height = 6
        properties = {
          title   = "ALB hosts unhealthy"
          view    = "singleValue"
          region  = var.aws_region
          stat    = "Maximum"
          period  = 60
          metrics = [["AWS/ApplicationELB", "UnHealthyHostCount", "LoadBalancer", aws_lb.this[0].arn_suffix, "TargetGroup", aws_lb_target_group.identity_api[0].arn_suffix, { label = "Unhealthy" }]]
        }
      },
    ] : []
  )

  application_widgets = concat(
    [
      {
        type   = "text"
        x      = 0
        y      = 0
        width  = 24
        height = 3
        properties = {
          markdown = "# LINX — Aplicação e Logs\nCampos do JSON: `level`, `service`, `logger`, `request_id`, `message`, `exception`. Logs sem JSON aparecem em `@message` e não entram no gráfico por serviço.\n\nRecomendação: janela de 3 h e refresh manual; o dashboard não fixa esses valores."
        }
      },
      {
        type   = "metric"
        x      = 0
        y      = 3
        width  = 12
        height = 7
        properties = {
          title   = "Erros por serviço"
          view    = "timeSeries"
          region  = var.aws_region
          stat    = "Sum"
          period  = 300
          metrics = [[{ expression = "SEARCH('{LINX/Application,Service} MetricName=\"LogErrorsByService\"', 'Sum', 300)", label = "Erros por serviço", id = "e1" }]]
        }
      },
      {
        type   = "log"
        x      = 12
        y      = 3
        width  = 12
        height = 7
        properties = {
          title  = "Top 10 mensagens de erro"
          region = var.aws_region
          query  = "SOURCE '${local.log_group_name}' | fields message | filter level = \"ERROR\" or level = \"CRITICAL\" | stats count(*) as ocorrencias by message | sort ocorrencias desc | limit 10"
          view   = "table"
        }
      },
      {
        type   = "metric"
        x      = 0
        y      = 10
        width  = 24
        height = 5
        properties = {
          title   = "Total de erros"
          view    = "timeSeries"
          region  = var.aws_region
          stat    = "Sum"
          period  = 300
          metrics = [["LINX/Application", "LogErrors", { label = "Erros" }]]
        }
      },
      {
        type   = "log"
        x      = 0
        y      = 15
        width  = 24
        height = 7
        properties = {
          title  = "Erros recentes"
          region = var.aws_region
          query  = "SOURCE '${local.log_group_name}' | fields @timestamp, level, service, logger, request_id, message | filter level = \"ERROR\" or level = \"CRITICAL\" | sort @timestamp desc | limit 50"
          view   = "table"
        }
      },
    ]
  )

  infrastructure_widgets = concat(
    [
      {
        type   = "text"
        x      = 0
        y      = 0
        width  = 24
        height = 3
        properties = {
          markdown = "# LINX — Infraestrutura\n${var.node_count} worker(s) + control plane. Memória, disco e saúde interna do K3s **não** são coletados.\n\nRecomendação: janela de 3 h e refresh manual; o dashboard não fixa esses valores."
        }
      },
      {
        type   = "metric"
        x      = 0
        y      = 3
        width  = 12
        height = 7
        properties = {
          title   = "CPU por nó"
          view    = "timeSeries"
          region  = var.aws_region
          stat    = "Average"
          period  = 300
          metrics = local.cpu_metrics
        }
      },
      {
        type   = "metric"
        x      = 12
        y      = 3
        width  = 12
        height = 7
        properties = {
          title   = "Status check failed"
          view    = "timeSeries"
          region  = var.aws_region
          stat    = "Maximum"
          period  = 60
          metrics = local.status_metrics
        }
      },
      {
        type   = "alarm"
        x      = 0
        y      = 10
        width  = 24
        height = 4
        properties = {
          title = "Alarmes de CPU e status"
          alarms = concat(
            [aws_cloudwatch_metric_alarm.master_cpu.arn, aws_cloudwatch_metric_alarm.master_status_check.arn],
            local.worker_alarm_arns
          )
          sortBy = "stateUpdatedTimestamp"
          states = ["ALARM", "INSUFFICIENT_DATA", "OK"]
        }
      },
    ],
    var.enable_alb ? [
      {
        type   = "metric"
        x      = 0
        y      = 14
        width  = 12
        height = 6
        properties = {
          title  = "ALB — 5XX e unhealthy"
          view   = "timeSeries"
          region = var.aws_region
          stat   = "Sum"
          period = 300
          metrics = [
            ["AWS/ApplicationELB", "HTTPCode_Target_5XX_Count", "LoadBalancer", aws_lb.this[0].arn_suffix, { label = "5XX" }],
            ["AWS/ApplicationELB", "UnHealthyHostCount", "LoadBalancer", aws_lb.this[0].arn_suffix, "TargetGroup", aws_lb_target_group.identity_api[0].arn_suffix, { label = "Unhealthy" }],
          ]
        }
      },
      {
        type   = "metric"
        x      = 12
        y      = 14
        width  = 12
        height = 6
        properties = {
          title  = "ALB — requisições e latência"
          view   = "timeSeries"
          region = var.aws_region
          stat   = "Average"
          period = 300
          metrics = [
            ["AWS/ApplicationELB", "RequestCount", "LoadBalancer", aws_lb.this[0].arn_suffix, { label = "Requisições" }],
            ["AWS/ApplicationELB", "TargetResponseTime", "LoadBalancer", aws_lb.this[0].arn_suffix, { label = "Latência média (s)" }],
          ]
        }
      },
    ] : []
  )
}
```

> **Nota de execução:** Terraform 1.17 rejeita `? [ ... ] : []` quando os dois
> ramos têm tamanhos de tupla diferentes. Cada widget condicional de ALB usa seu
> próprio `var.enable_alb ? tolist([ ... ]) : tolist([])`; agrupar dois widgets
> no mesmo `tolist` falha porque eles têm shapes de `metrics` diferentes. A
> validação com provider mockado cobre `enable_alb = true` e `false`.

- [ ] **Step 2: Criar os três dashboards**

```hcl
resource "aws_cloudwatch_dashboard" "overview" {
  dashboard_name = "${local.name_prefix}-dashboard-overview"
  dashboard_body = jsonencode({ widgets = local.overview_widgets })
}

resource "aws_cloudwatch_dashboard" "application" {
  dashboard_name = "${local.name_prefix}-dashboard-application"
  dashboard_body = jsonencode({ widgets = local.application_widgets })
}

resource "aws_cloudwatch_dashboard" "infrastructure" {
  dashboard_name = "${local.name_prefix}-dashboard-infrastructure"
  dashboard_body = jsonencode({ widgets = local.infrastructure_widgets })
}
```

- [ ] **Step 3: Criar as quatro consultas salvas**

```hcl
resource "aws_cloudwatch_query_definition" "errors_last_hour" {
  name            = "${local.name_prefix}-query-errors-last-hour"
  log_group_names = [aws_cloudwatch_log_group.k3s.name]
  query_string    = <<-QUERY
    fields @timestamp, level, service, logger, request_id, message
    | filter level = "ERROR" or level = "CRITICAL"
    | sort @timestamp desc
    | limit 50
  QUERY
}

resource "aws_cloudwatch_query_definition" "errors_by_service" {
  name            = "${local.name_prefix}-query-errors-by-service"
  log_group_names = [aws_cloudwatch_log_group.k3s.name]
  query_string    = <<-QUERY
    fields service
    | filter level = "ERROR" or level = "CRITICAL"
    | stats count(*) as erros by service
    | sort erros desc
  QUERY
}

resource "aws_cloudwatch_query_definition" "top_error_messages" {
  name            = "${local.name_prefix}-query-top-error-messages"
  log_group_names = [aws_cloudwatch_log_group.k3s.name]
  query_string    = <<-QUERY
    fields message
    | filter level = "ERROR" or level = "CRITICAL"
    | stats count(*) as ocorrencias by message
    | sort ocorrencias desc
    | limit 10
  QUERY
}

resource "aws_cloudwatch_query_definition" "request_trace" {
  name            = "${local.name_prefix}-query-request-trace"
  log_group_names = [aws_cloudwatch_log_group.k3s.name]
  query_string    = <<-QUERY
    fields @timestamp, level, service, logger, request_id, message, exception
    | filter request_id = "SUBSTITUA_PELO_ID"
    | sort @timestamp asc
  QUERY
}
```

- [ ] **Step 4: Adicionar outputs**

Em `infra/terraform/outputs.tf`:

```hcl
output "cloudwatch_dashboard_urls" {
  description = "URLs dos dashboards CloudWatch por domínio."
  value = {
    overview       = "https://${var.aws_region}.console.aws.amazon.com/cloudwatch/home?region=${var.aws_region}#dashboards:name=${aws_cloudwatch_dashboard.overview.dashboard_name}"
    application    = "https://${var.aws_region}.console.aws.amazon.com/cloudwatch/home?region=${var.aws_region}#dashboards:name=${aws_cloudwatch_dashboard.application.dashboard_name}"
    infrastructure = "https://${var.aws_region}.console.aws.amazon.com/cloudwatch/home?region=${var.aws_region}#dashboards:name=${aws_cloudwatch_dashboard.infrastructure.dashboard_name}"
  }
}

output "cloudwatch_query_names" {
  description = "Consultas Logs Insights salvas para o Log Group do cluster."
  value = [
    aws_cloudwatch_query_definition.errors_last_hour.name,
    aws_cloudwatch_query_definition.errors_by_service.name,
    aws_cloudwatch_query_definition.top_error_messages.name,
    aws_cloudwatch_query_definition.request_trace.name,
  ]
}
```

- [ ] **Step 5: Validar sintaxe e plano**

Run:
```bash
terraform -chdir=infra/terraform fmt
terraform -chdir=infra/terraform validate
terraform -chdir=infra/terraform plan -no-color | tee /tmp/opencode/tf-plan-task2.txt
```

Expected: 3 `aws_cloudwatch_dashboard`, 4 `aws_cloudwatch_query_definition` e
2 outputs no plano. Nenhum erro de tipo no `jsonencode`.

- [ ] **Step 6: Rodar o teste mockado dos dois caminhos de ALB**

```bash
terraform -chdir=infra/terraform test -no-color
```

Expected: `alb_disabled` e `alb_enabled` passam; o segundo confirma que os
widgets de ALB entram no body. Esse teste teria pego o bug de `tolist`.

- [ ] **Step 7: Commit**

```bash
git add infra/terraform/observability.tf
git add infra/terraform/outputs.tf
git add infra/terraform/tests/cloudwatch.tftest.hcl
git commit -m "feat(observability): adiciona dashboards e consultas do CloudWatch (#$ISSUE)"
```

---

### Task 3: Fluent Bit — novo Log Group

**Files:**
- Modify: `infra/kubernetes/base/fluent-bit.yaml`

**Interfaces:**
- Consumes: Log Group `/linx/dev/k3s/containers` da Task 1.
- Produces: DaemonSet enviando para o grupo novo.

- [ ] **Step 1: Atualizar a variável de ambiente**

Trocar:

```yaml
- name: LOG_GROUP_NAME
  value: /linx/k3s/containers
```

por:

```yaml
- name: LOG_GROUP_NAME
  value: /linx/dev/k3s/containers
```

- [ ] **Step 2: Validar o manifesto renderizado**

Run:
```bash
kubectl kustomize infra/kubernetes | grep -A2 'name: LOG_GROUP_NAME'
```

Expected: `value: /linx/dev/k3s/containers`.

- [ ] **Step 3: Commit**

```bash
git add infra/kubernetes/base/fluent-bit.yaml
git commit -m "feat(observability): aponta Fluent Bit para o Log Group com ambiente (#$ISSUE)"
```

---

### Task 4: Documentação principal — fonte única

**Files:**
- Modify: `docs/devops/cloudwatch.md`

**Interfaces:**
- Consumes: nomes, dashboards, consultas e alarmes das Tasks 1–3.
- Produces: guia único referenciado pelos READMEs.

- [ ] **Step 1: Reescrever a introdução e o catálogo**

Manter a página nesta ordem: comece por aqui, o que é coletado, nomes e
convenções, dashboards, consultas salvas, alarmes e SNS, demo, ordem de
aplicação, troubleshooting, segurança e custos. Remover seções duplicadas dos
READMEs em vez de copiá-las para cá.

A página deve começar com:

```markdown
# CloudWatch: dashboards, logs e alarmes

Este é o guia único de observabilidade do cluster K3s. Os READMEs de Terraform
e Kubernetes apontam para cá.

## Comece por aqui

| Dashboard | Pergunta que responde | Quando abrir |
| --- | --- | --- |
| `linx-dev-dashboard-overview` | O sistema está saudável agora? | Primeiro olhar e apresentação |
| `linx-dev-dashboard-application` | Qual serviço está com problema? | Investigar erros de aplicação |
| `linx-dev-dashboard-infrastructure` | As máquinas e o ALB estão de pé? | Suspeita de infraestrutura |

Os links diretos saem de `terraform output cloudwatch_dashboard_urls`.
```

- [ ] **Step 2: Documentar nomes e serviços**

Adicionar uma tabela com a convenção da seção 7 do spec e uma nota:

```markdown
O campo `service` segue o rename da PR #342: `control-api` (diretório
`control_api`, antes `controle_api`), `identity-api`, `jobs-worker`,
`jobs-status-worker`, `docker-provisioner` e `client-agent`. `agent-bridge` está
deprecado; logs antigos podem aparecer até expirarem da retenção. A PR #342 já
está integrada ao `develop`; o dashboard mostra o que existir.
```

- [ ] **Step 3: Colar as quatro consultas e o roteiro de demo**

Incluir as consultas da seção 9 do spec em blocos copiáveis e o roteiro da
seção 14, incluindo o passo 0 de confirmação do SNS:

```bash
TOPIC_ARN=$(terraform -chdir=infra/terraform output -raw sns_alerts_topic_arn)
aws sns list-subscriptions-by-topic --topic-arn "$TOPIC_ARN" --region us-east-2
aws sns publish --topic-arn "$TOPIC_ARN" --region us-east-2 \
  --message "Teste de notificação do LINX CloudWatch"
```

Explicar que `PendingConfirmation` exige confirmação no e-mail; sem ela o
alarme muda no console, mas não há entrega.

- [ ] **Step 4: Atualizar alarmes, troubleshooting e custos**

Substituir a tabela de alarmes pelos nomes novos. Na seção de custos, registrar:

- 3 dashboards dentro do limite gratuito;
- Logs Insights cobra por volume consultado; o `DashboardBody` não fixa janela
  nem refresh, então a doc recomenda 1 h (Visão Geral) e 3 h (Aplicação/
  Infraestrutura) com refresh manual, e avisa para não deixar o painel aberto
  sem necessidade;
- retenção padrão de 7 dias.

No troubleshooting, trocar `/linx/k3s/containers` por
`/linx/dev/k3s/containers` em todos os comandos e explicar a janela de
transição descrita no spec.

- [ ] **Step 5: Verificar que não sobrou nome antigo**

Run:
```bash
grep -nE 'LINX/Logs|ErrorCount|linx-dev-log-errors|/linx/k3s/containers|linx-dev-master|linx-dev-worker-[0-9]+-(cpu|status)' docs/devops/cloudwatch.md
```

Expected: nenhuma saída. Exceção permitida: uma menção histórica explícita na
seção de migração, se necessária; prefira remover.

- [ ] **Step 6: Commit**

```bash
git add docs/devops/cloudwatch.md
git commit -m "docs(observability): consolida guia do CloudWatch em fonte única (#$ISSUE)"
```

---

### Task 5: Referências nos READMEs e entrega

**Files:**
- Modify: `infra/terraform/README.md`
- Modify: `infra/kubernetes/README.md`
- Modify: `docs/entrega-4.md`
- Modify: `PROGRESS.md`

**Interfaces:**
- Consumes: `docs/devops/cloudwatch.md` da Task 4.
- Produces: nenhuma duplicação da lista de alarmes/consultas.

- [ ] **Step 1: Enxugar o README do Terraform**

Substituir a seção “CloudWatch e SNS” por um resumo curto com link:

```markdown
## CloudWatch e SNS

O Terraform cria o Log Group `/linx/dev/k3s/containers`, dois filtros de métrica,
os alarmes, três dashboards e quatro consultas salvas. O Fluent Bit é um
DaemonSet aplicado separadamente.

Catálogo, nomes, consultas, demo e troubleshooting:
[`docs/devops/cloudwatch.md`](../../docs/devops/cloudwatch.md).
```

Não manter a lista duplicada de alarmes nem os comandos longos de verificação
que já estão no guia.

- [ ] **Step 2: Enxugar o README do Kubernetes**

Na seção “Logs no CloudWatch”, manter apenas a explicação do DaemonSet e o novo
`LOG_GROUP_NAME`, com link para o guia. Remover a lista de alarmes e comandos
repetidos.

- [ ] **Step 3: Atualizar a entrega 4**

Trocar referências antigas (`LINX/Logs`, `ErrorCount`, `linx-dev-log-errors`,
`/linx/k3s/containers`) pelos nomes novos e citar os três dashboards. A entrega
é histórica; não reescrever o que foi feito, apenas corrigir o estado atual.

- [ ] **Step 4: Atualizar o PROGRESS**

Na linha de CloudWatch/Fluent Bit, trocar a descrição por:

```markdown
| CloudWatch/Fluent Bit | 3 dashboards por domínio, nomes padronizados, Log Group com ambiente, consultas Logs Insights e documentação única. | ✅ Implementado | #<ISSUE> |
```

- [ ] **Step 5: Verificar referências antigas**

Run:
```bash
grep -nE 'LINX/Logs|ErrorCount|linx-dev-log-errors|/linx/k3s/containers|Sem dashboard' \
  infra/terraform/README.md infra/kubernetes/README.md docs/entrega-4.md PROGRESS.md
```

Expected: nenhuma saída.

- [ ] **Step 6: Commit**

```bash
git add infra/terraform/README.md
git add infra/kubernetes/README.md
git add docs/entrega-4.md
git add PROGRESS.md
git commit -m "docs(observability): atualiza referências dos dashboards do CloudWatch (#$ISSUE)"
```

---

### Task 6: Aplicar, validar e ensaiar a demo

**Files:**
- Nenhum arquivo novo; correções pontuais voltam às tasks anteriores.

**Interfaces:**
- Consumes: Tasks 1–5.
- Produces: dashboards e logs validados na AWS.

- [ ] **Step 1: Aplicar o Terraform**

Run:
```bash
terraform -chdir=infra/terraform apply
```

Expected: novo Log Group, alarmes recriados, 3 dashboards e 4 consultas criados.
`create_before_destroy` cria o grupo novo e destrói o antigo **no mesmo apply**;
ele não redireciona o Fluent Bit. Anotar o instante do fim do apply: a janela de
transição começa aqui e vai até o rollout da Task 6 Step 2.

- [ ] **Step 2: Fazer o rollout imediatamente**

Run:
```bash
kubectl apply -f infra/kubernetes/base/fluent-bit.yaml
kubectl -n linx rollout status ds/fluent-bit
kubectl -n linx get ds fluent-bit
```

Expected: rollout concluído. Usar o arquivo específico do Fluent Bit, não
`kubectl apply -k infra/kubernetes`: o kustomize reaplica todos os workloads e
esta entrega só precisa do Fluent Bit. Se o apply do Terraform falhar, não fazer
o rollout e corrigir antes.

- [ ] **Step 3: Confirmar coleta no grupo novo**

Run:
```bash
kubectl -n linx run cloudwatch-check \
  --rm -it --restart=Never --image=busybox:1.36 -- \
  sh -c 'echo "{\"level\":\"INFO\",\"service\":\"cloudwatch-check\",\"message\":\"marker-$(date +%s)\"}"'
sleep 10
aws logs filter-log-events \
  --region us-east-2 \
  --log-group-name /linx/dev/k3s/containers \
  --filter-pattern '{ $.service = "cloudwatch-check" }' \
  --query 'events[].message' --output text
```

Expected: a mensagem com `marker-` aparece. Se não aparecer, verificar
`kubectl -n linx logs ds/fluent-bit` e o `LOG_GROUP_NAME`.

- [ ] **Step 4: Validar dashboards e consultas**

Run:
```bash
aws cloudwatch list-dashboards --region us-east-2 \
  --dashboard-name-prefix linx-dev-dashboard-

aws cloudwatch get-dashboard --region us-east-2 \
  --dashboard-name linx-dev-dashboard-overview \
  --query 'DashboardBody' --output text | python3 -m json.tool >/dev/null

aws logs describe-query-definitions --region us-east-2 \
  --query-definition-name-prefix linx-dev-query-

aws cloudwatch describe-alarms --region us-east-2 \
  --alarm-name-prefix linx-dev- \
  --query 'MetricAlarms[].{Name:AlarmName,State:StateValue}' --output table
```

Expected: 3 dashboards; JSON válido; 4 consultas; alarmes com nomes novos.
Abrir os três dashboards no console, selecionar 1 h na Visão Geral e 3 h em
Aplicação/Infraestrutura, e conferir que não há widget “No data” inesperado.
Lembrar: janela e refresh são do visualizador; o JSON não os fixa.

- [ ] **Step 5: Testar ALB desabilitado**

Se `enable_alb = false`, confirmar que o corpo do dashboard não contém
`AWS/ApplicationELB`:

```bash
aws cloudwatch get-dashboard --region us-east-2 \
  --dashboard-name linx-dev-dashboard-overview \
  --query 'DashboardBody' --output text | grep -c 'AWS/ApplicationELB'
```

Expected: `0`.

Se `enable_alb = true`, esta verificação não se aplica; nesse caso o caminho
ALB é validado separadamente, com o overlay nodeport e tráfego real. A demo
padrão permanece com `enable_alb = false`.

- [ ] **Step 6: Testar métrica por serviço e cardinalidade**

Run:
```bash
kubectl -n linx run cloudwatch-metrics \
  --rm -it --restart=Never --image=busybox:1.36 -- \
  sh -c 'for i in 1 2 3 4 5 6; do echo "{\"level\":\"ERROR\",\"service\":\"demo\",\"message\":\"erro demo $i\"}"; done'
sleep 60
# Métricas de log podem levar alguns minutos para aparecer; repetir até 5 min.
aws cloudwatch get-metric-statistics \
  --region us-east-2 --namespace LINX/Application \
  --metric-name LogErrorsByService \
  --dimensions Name=Service,Value=demo \
  --start-time "$(date -u -d '15 minutes ago' +%Y-%m-%dT%H:%M:%SZ)" \
  --end-time "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
  --period 300 --statistics Sum
```

Expected: `Datapoints` com `Sum` igual a 6 (ou próximo, conforme agregação).
Confirmar que `service` é um valor fixo, não `request_id`/tenant.

- [ ] **Step 7: Ensaio da demo e SNS**

Seguir o passo 0 da seção 14 do spec (confirmar subscription e publicar teste).
Depois rodar o roteiro completo. Expected: alarme muda para `ALARM` após o
período; e-mail chega se a subscription estiver confirmada.

- [ ] **Step 8: Commit de correções, se houver**

Se a validação exigir ajuste:

```bash
git add <arquivo-corrigido>
git commit -m "fix(observability): ajusta dashboard após validação na AWS (#$ISSUE)"
```

Se não houver correção, não criar commit vazio.

---

## Self-Review

- [x] Spec coberto: dashboards (Task 2), nomes (Tasks 1–2), consultas (Task 2),
  docs (Tasks 4–5), Log Group/Fluent Bit (Tasks 1 e 3), ALB (Task 2), demo/SNS
  (Tasks 4 e 6).
- [x] Nomes consistentes: `LogErrors`, `LogErrorsByService`,
  `linx-dev-dashboard-*`, `linx-dev-query-*`, `linx-dev-alb-identity-api-unhealthy`.
- [x] Nenhum passo depende de teste unitário inexistente; validação é
  `terraform fmt/validate/plan` + comandos AWS de leitura.
- [x] Review Focus tem um passo de verificação em Task 6 para cada risco.
- [x] PR #342 já integrada; rollout usa `kubectl apply -f` do Fluent Bit.
- [x] `DashboardBody` não controla janela/refresh; a recomendação 1 h/3 h fica
  nos textos e na documentação, não em código.
- [x] ALB default `false`; a demo padrão não depende dele e o caminho `true` é
  validação separada.
- [x] Commits usam `git add` explícito e referenciam a issue.
