# Observabilidade — CloudWatch, SNS e alarmes

###############################################################################
# CloudWatch — log group, SNS e filtro de erros
###############################################################################

resource "aws_cloudwatch_log_group" "k3s" {
  name              = "/linx/${var.environment}/k3s/containers"
  retention_in_days = var.log_retention_days

  lifecycle {
    create_before_destroy = true
  }

  tags = {
    Name = "${local.name_prefix}-k3s-containers"
  }
}

resource "aws_sns_topic" "alerts" {
  name = "${local.name_prefix}-alerts"

  tags = {
    Name = "${local.name_prefix}-alerts"
  }
}

# Subscription por e-mail exige confirmação no console/e-mail da AWS.
resource "aws_sns_topic_subscription" "alerts_email" {
  count = var.alert_email != "" ? 1 : 0

  topic_arn = aws_sns_topic.alerts.arn
  protocol  = "email"
  endpoint  = var.alert_email
}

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

###############################################################################
# Alarmes CloudWatch
###############################################################################

resource "aws_cloudwatch_metric_alarm" "master_cpu" {
  alarm_name          = "${local.name_prefix}-cpu-control-plane-high"
  alarm_description   = "CPU do control plane K3s acima de ${var.cpu_alarm_threshold}% por 10 minutos. Ver dashboard ${local.name_prefix}-dashboard-infrastructure."
  namespace           = "AWS/EC2"
  metric_name         = "CPUUtilization"
  dimensions          = { InstanceId = aws_instance.master.id }
  statistic           = "Average"
  period              = 300
  evaluation_periods  = 2
  threshold           = var.cpu_alarm_threshold
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "missing"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]
}

resource "aws_cloudwatch_metric_alarm" "worker_asg_capacity" {
  alarm_name          = "${local.name_prefix}-worker-capacity-low"
  alarm_description   = "ASG de workers com menos de ${var.node_count} instâncias in-service por 2 minutos (multi-AZ). Ver dashboard ${local.name_prefix}-dashboard-infrastructure."
  namespace           = "AWS/AutoScaling"
  metric_name         = "GroupInServiceInstances"
  dimensions          = { AutoScalingGroupName = aws_autoscaling_group.worker.name }
  statistic           = "Minimum"
  period              = 60
  evaluation_periods  = 2
  threshold           = var.node_count
  comparison_operator = "LessThanThreshold"
  treat_missing_data  = "breaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]
}

resource "aws_cloudwatch_metric_alarm" "master_status_check" {
  alarm_name          = "${local.name_prefix}-status-control-plane-failed"
  alarm_description   = "StatusCheckFailed do control plane K3s (2 avaliações de 60s). Ver dashboard ${local.name_prefix}-dashboard-infrastructure."
  namespace           = "AWS/EC2"
  metric_name         = "StatusCheckFailed"
  dimensions          = { InstanceId = aws_instance.master.id }
  statistic           = "Maximum"
  period              = 60
  evaluation_periods  = 2
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "missing"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]
}

resource "aws_cloudwatch_metric_alarm" "log_errors" {
  alarm_name          = "${local.name_prefix}-logs-errors-total"
  alarm_description   = "5 ou mais logs ERROR/CRITICAL em 5 minutos (Fluent Bit envia ao CloudWatch). Ver dashboard ${local.name_prefix}-dashboard-application."
  namespace           = "LINX/Application"
  metric_name         = "LogErrors"
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 5
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]
}

resource "aws_cloudwatch_metric_alarm" "alb_target_5xx" {
  count = var.enable_alb ? 1 : 0

  alarm_name          = "${local.name_prefix}-alb-5xx-target"
  alarm_description   = "5 ou mais respostas 5XX do ALB em 5 minutos. Ver dashboard ${local.name_prefix}-dashboard-infrastructure."
  namespace           = "AWS/ApplicationELB"
  metric_name         = "HTTPCode_Target_5XX_Count"
  dimensions          = { LoadBalancer = aws_lb.this[0].arn_suffix }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 5
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]
}

resource "aws_cloudwatch_metric_alarm" "alb_unhealthy_hosts" {
  count = var.enable_alb ? 1 : 0

  alarm_name        = "${local.name_prefix}-alb-identity-api-unhealthy"
  alarm_description = "Pelo menos um target do target group identity_api está unhealthy. Ver dashboard ${local.name_prefix}-dashboard-infrastructure."
  namespace         = "AWS/ApplicationELB"
  metric_name       = "UnHealthyHostCount"
  dimensions = {
    LoadBalancer = aws_lb.this[0].arn_suffix
    TargetGroup  = aws_lb_target_group.identity_api[0].arn_suffix
  }
  statistic           = "Maximum"
  period              = 60
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]
}

###############################################################################
# Métricas EMF (LINX/Application) e SLO operacional (#455)
#
# Dimensões permitidas: Service, TenantId, AppId. Os emissores publicam também
# o agregado somente com Service; estes alarmes usam o agregado sem TenantId
# (um alarme com dimensão TenantId não dispararia só por Service). A visão
# filtrável por tenant/app fica no dashboard e na API read-only do control_api.
###############################################################################

resource "aws_cloudwatch_metric_alarm" "observability_ingest_failed" {
  alarm_name          = "${local.name_prefix}-observability-ingest-failed"
  alarm_description   = "Falhas definitivas de ingestão de telemetria (>=5 em 5 min). Ver dashboard ${local.name_prefix}-dashboard-observability."
  namespace           = "LINX/Application"
  metric_name         = "IngestFailed"
  dimensions          = { Service = "telemetry-consumer" }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 5
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]
}

resource "aws_cloudwatch_metric_alarm" "observability_ingest_dlq" {
  alarm_name          = "${local.name_prefix}-observability-ingest-dlq"
  alarm_description   = "Mensagem de telemetria enviada para DLQ (>=1 em 5 min). Ver dashboard ${local.name_prefix}-dashboard-observability."
  namespace           = "LINX/Application"
  metric_name         = "IngestDeadLettered"
  dimensions          = { Service = "telemetry-consumer" }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]
}

resource "aws_cloudwatch_metric_alarm" "observability_ingest_latency" {
  alarm_name          = "${local.name_prefix}-observability-ingest-latency-p95"
  alarm_description   = "Latência P95 de ingestão acima de 1000 ms por 10 min. Ver dashboard ${local.name_prefix}-dashboard-observability."
  namespace           = "LINX/Application"
  metric_name         = "IngestLatency"
  dimensions          = { Service = "telemetry-consumer" }
  extended_statistic  = "p95"
  period              = 300
  evaluation_periods  = 2
  threshold           = 1000
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]
}

resource "aws_cloudwatch_metric_alarm" "observability_routing_failed" {
  alarm_name          = "${local.name_prefix}-observability-routing-failed"
  alarm_description   = "Falhas de publicação confirmada no roteamento MQTT->RabbitMQ (>=5 em 5 min). Ver dashboard ${local.name_prefix}-dashboard-observability."
  namespace           = "LINX/Application"
  metric_name         = "RoutingFailed"
  dimensions          = { Service = "routing" }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 5
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]
}

resource "aws_cloudwatch_metric_alarm" "observability_webhook_failed" {
  alarm_name          = "${local.name_prefix}-observability-webhook-failed"
  alarm_description   = "Falhas de entrega de webhook (>=10 em 5 min). Ver dashboard ${local.name_prefix}-dashboard-observability."
  namespace           = "LINX/Application"
  metric_name         = "WebhookFailed"
  dimensions          = { Service = "telemetry-edge" }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 10
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]
}

resource "aws_cloudwatch_metric_alarm" "observability_webhook_dlq" {
  alarm_name          = "${local.name_prefix}-observability-webhook-dlq"
  alarm_description   = "Entrega de webhook encerrada como dead/DLQ (>=1 em 5 min). Ver dashboard ${local.name_prefix}-dashboard-observability."
  namespace           = "LINX/Application"
  metric_name         = "WebhookDeadLettered"
  dimensions          = { Service = "telemetry-edge" }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]
}

resource "aws_cloudwatch_metric_alarm" "observability_stream_gaps" {
  alarm_name          = "${local.name_prefix}-observability-stream-gaps"
  alarm_description   = "Frame de gap emitido em stream SSE (>=1 em 5 min). Ver dashboard ${local.name_prefix}-dashboard-observability."
  namespace           = "LINX/Application"
  metric_name         = "StreamGaps"
  dimensions          = { Service = "telemetry-edge" }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]
}

resource "aws_cloudwatch_metric_alarm" "observability_queue_lag" {
  alarm_name          = "${local.name_prefix}-observability-queue-lag"
  alarm_description   = "Lag de filas RabbitMQ dos tenants acima de 1000 mensagens ready. Ver dashboard ${local.name_prefix}-dashboard-observability."
  namespace           = "LINX/Application"
  metric_name         = "QueueLag"
  dimensions          = { Service = "control-api" }
  statistic           = "Maximum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 1000
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]
}

###############################################################################
# Dashboards e consultas salvas
###############################################################################

locals {
  log_group_name = aws_cloudwatch_log_group.k3s.name

  worker_alarm_arns = [aws_cloudwatch_metric_alarm.worker_asg_capacity.arn]

  all_alarm_arns = concat(
    [
      aws_cloudwatch_metric_alarm.master_cpu.arn,
      aws_cloudwatch_metric_alarm.master_status_check.arn,
      aws_cloudwatch_metric_alarm.log_errors.arn,
      aws_cloudwatch_metric_alarm.observability_ingest_failed.arn,
      aws_cloudwatch_metric_alarm.observability_ingest_dlq.arn,
      aws_cloudwatch_metric_alarm.observability_ingest_latency.arn,
      aws_cloudwatch_metric_alarm.observability_routing_failed.arn,
      aws_cloudwatch_metric_alarm.observability_webhook_failed.arn,
      aws_cloudwatch_metric_alarm.observability_webhook_dlq.arn,
      aws_cloudwatch_metric_alarm.observability_stream_gaps.arn,
      aws_cloudwatch_metric_alarm.observability_queue_lag.arn,
    ],
    local.worker_alarm_arns,
    var.enable_alb ? [
      aws_cloudwatch_metric_alarm.alb_target_5xx[0].arn,
      aws_cloudwatch_metric_alarm.alb_unhealthy_hosts[0].arn,
    ] : []
  )

  cpu_metrics = [
    ["AWS/EC2", "CPUUtilization", "InstanceId", aws_instance.master.id, { label = "Control plane" }],
    ["AWS/AutoScaling", "GroupInServiceInstances", "AutoScalingGroupName", aws_autoscaling_group.worker.name, { label = "Workers in-service" }],
  ]

  status_metrics = [
    ["AWS/EC2", "StatusCheckFailed", "InstanceId", aws_instance.master.id, { label = "Control plane" }],
  ]

  overview_widgets = concat(
    [
      {
        type   = "text"
        x      = 0
        y      = 0
        width  = 24
        height = 3
        properties = {
          markdown = "# LINX — Visão Geral\nAmbiente **${var.environment}** · região `${var.aws_region}` · retenção de logs: ${var.log_retention_days} dias.\n\n**Verde** = OK · **vermelho** = alarme · **cinza** = sem dados.\n\nSelecione a janela de 1 h e refresh manual no console; o dashboard não fixa esses valores."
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
    var.enable_alb ? tolist([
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
    ]) : tolist([]),
    var.enable_alb ? tolist([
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
    ]) : tolist([])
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
          markdown = "# LINX — Infraestrutura\n${var.node_count} worker(s) em ASG multi-AZ + control plane. Memória, disco e saúde interna do K3s **não** são coletados.\n\nRecomendação: janela de 3 h e refresh manual; o dashboard não fixa esses valores."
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
    var.enable_alb ? tolist([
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
          metrics = [
            ["AWS/ApplicationELB", "HTTPCode_Target_5XX_Count", "LoadBalancer", aws_lb.this[0].arn_suffix, { label = "5XX", stat = "Sum", period = 300 }],
            ["AWS/ApplicationELB", "UnHealthyHostCount", "LoadBalancer", aws_lb.this[0].arn_suffix, "TargetGroup", aws_lb_target_group.identity_api[0].arn_suffix, { label = "Unhealthy", stat = "Maximum", period = 60 }],
          ]
        }
      },
    ]) : tolist([]),
    var.enable_alb ? tolist([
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
          metrics = [
            ["AWS/ApplicationELB", "RequestCount", "LoadBalancer", aws_lb.this[0].arn_suffix, { label = "Requisições", stat = "Sum", period = 300 }],
            ["AWS/ApplicationELB", "TargetResponseTime", "LoadBalancer", aws_lb.this[0].arn_suffix, { label = "Latência média (s)", stat = "Average", period = 300 }],
          ]
        }
      },
    ]) : tolist([])
  )
  observability_widgets = concat(
    [
      {
        type   = "text"
        x      = 0
        y      = 0
        width  = 24
        height = 4
        properties = {
          markdown = "# LINX — Observabilidade operacional\nNamespace **LINX/Application** · dimensões fixas **Service**, **TenantId**, **AppId** (nunca device/EUI/webhook/delivery/connection/queue/URL/erro/mensagem). Os alarmes usam o agregado **Service** sem tenant; a visão filtrável read-only por tenant/app fica em `GET /api/v1/tenant/{tenant_id}/observability/{slo,metrics,queues}` (TenantId/AppId vêm do token/banco, nunca de query/body). SLO é operacional; notificação ao cliente e frontend estão fora do escopo."
        }
      },
      {
        type   = "metric"
        x      = 0
        y      = 4
        width  = 12
        height = 6
        properties = {
          title  = "Ingestão — processados/falhas/DLQ"
          view   = "timeSeries"
          region = var.aws_region
          stat   = "Sum"
          period = 300
          metrics = [
            ["LINX/Application", "IngestProcessed", "Service", "telemetry-consumer", { label = "Processados" }],
            ["LINX/Application", "IngestFailed", "Service", "telemetry-consumer", { label = "Falhas" }],
            ["LINX/Application", "IngestDeadLettered", "Service", "telemetry-consumer", { label = "DLQ" }],
            ["LINX/Application", "IngestRejected", "Service", "telemetry-consumer", { label = "Rejeitados" }],
          ]
        }
      },
      {
        type   = "metric"
        x      = 12
        y      = 4
        width  = 12
        height = 6
        properties = {
          title  = "Ingestão — latência (ms, média e P95)"
          view   = "timeSeries"
          region = var.aws_region
          stat   = "Average"
          period = 300
          metrics = [
            ["LINX/Application", "IngestLatency", "Service", "telemetry-consumer", { label = "Média", stat = "Average", period = 300 }],
            ["LINX/Application", "IngestLatency", "Service", "telemetry-consumer", { label = "P95", stat = "p95", period = 300 }],
          ]
        }
      },
      {
        type   = "metric"
        x      = 0
        y      = 10
        width  = 12
        height = 6
        properties = {
          title  = "Roteamento e edge"
          view   = "timeSeries"
          region = var.aws_region
          stat   = "Sum"
          period = 300
          metrics = [
            ["LINX/Application", "RoutingPublished", "Service", "routing", { label = "Routing publicado" }],
            ["LINX/Application", "RoutingFailed", "Service", "routing", { label = "Routing falha" }],
            ["LINX/Application", "EdgeConsumed", "Service", "telemetry-edge", { label = "Edge consumido" }],
            ["LINX/Application", "EdgeRejected", "Service", "telemetry-edge", { label = "Edge rejeitado" }],
          ]
        }
      },
      {
        type   = "metric"
        x      = 12
        y      = 10
        width  = 12
        height = 6
        properties = {
          title  = "Stream e webhooks"
          view   = "timeSeries"
          region = var.aws_region
          stat   = "Sum"
          period = 300
          metrics = [
            ["LINX/Application", "StreamPublished", "Service", "telemetry-edge", { label = "Stream publicado" }],
            ["LINX/Application", "StreamGaps", "Service", "telemetry-edge", { label = "SSE gaps" }],
            ["LINX/Application", "WebhookDelivered", "Service", "telemetry-edge", { label = "Webhook entregue" }],
            ["LINX/Application", "WebhookFailed", "Service", "telemetry-edge", { label = "Webhook falha" }],
            ["LINX/Application", "WebhookDeadLettered", "Service", "telemetry-edge", { label = "Webhook DLQ" }],
          ]
        }
      },
      {
        type   = "metric"
        x      = 0
        y      = 16
        width  = 12
        height = 6
        properties = {
          title  = "Filas RabbitMQ (Management API)"
          view   = "timeSeries"
          region = var.aws_region
          stat   = "Maximum"
          period = 300
          metrics = [
            ["LINX/Application", "QueueDepth", "Service", "control-api", { label = "Depth" }],
            ["LINX/Application", "QueueLag", "Service", "control-api", { label = "Lag (ready)" }],
            ["LINX/Application", "QueueUnacked", "Service", "control-api", { label = "Unacked" }],
          ]
        }
      },
      {
        type   = "metric"
        x      = 12
        y      = 16
        width  = 12
        height = 6
        properties = {
          title  = "Séries por tenant/app (filtro operacional)"
          view   = "timeSeries"
          region = var.aws_region
          stat   = "Sum"
          period = 300
          metrics = [
            [{ expression = "SEARCH('{LINX/Application,Service,TenantId,AppId} MetricName=\"IngestProcessed\"', 'Sum', 300)", label = "IngestProcessed por tenant/app", id = "e1" }],
            [{ expression = "SEARCH('{LINX/Application,Service,TenantId,AppId} MetricName=\"WebhookDeadLettered\"', 'Sum', 300)", label = "WebhookDeadLettered por tenant/app", id = "e2" }],
          ]
        }
      },
      {
        type   = "alarm"
        x      = 0
        y      = 22
        width  = 24
        height = 4
        properties = {
          title = "Alarmes operacionais (agregado por Service)"
          alarms = [
            aws_cloudwatch_metric_alarm.observability_ingest_failed.arn,
            aws_cloudwatch_metric_alarm.observability_ingest_dlq.arn,
            aws_cloudwatch_metric_alarm.observability_ingest_latency.arn,
            aws_cloudwatch_metric_alarm.observability_routing_failed.arn,
            aws_cloudwatch_metric_alarm.observability_webhook_failed.arn,
            aws_cloudwatch_metric_alarm.observability_webhook_dlq.arn,
            aws_cloudwatch_metric_alarm.observability_stream_gaps.arn,
            aws_cloudwatch_metric_alarm.observability_queue_lag.arn,
          ]
          sortBy = "stateUpdatedTimestamp"
          states = ["ALARM", "INSUFFICIENT_DATA", "OK"]
        }
      },
    ]
  )
}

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

resource "aws_cloudwatch_dashboard" "observability" {
  dashboard_name = "${local.name_prefix}-dashboard-observability"
  dashboard_body = jsonencode({ widgets = local.observability_widgets })
}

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
