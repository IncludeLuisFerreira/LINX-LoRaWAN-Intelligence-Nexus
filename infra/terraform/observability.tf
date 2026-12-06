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

resource "aws_cloudwatch_metric_alarm" "worker_cpu" {
  count = var.node_count

  alarm_name          = "${local.name_prefix}-cpu-worker-${count.index}-high"
  alarm_description   = "CPU do worker ${count.index} acima de ${var.cpu_alarm_threshold}% por 10 minutos. Ver dashboard ${local.name_prefix}-dashboard-infrastructure."
  namespace           = "AWS/EC2"
  metric_name         = "CPUUtilization"
  dimensions          = { InstanceId = aws_instance.worker[count.index].id }
  statistic           = "Average"
  period              = 300
  evaluation_periods  = 2
  threshold           = var.cpu_alarm_threshold
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "missing"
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

resource "aws_cloudwatch_metric_alarm" "worker_status_check" {
  count = var.node_count

  alarm_name          = "${local.name_prefix}-status-worker-${count.index}-failed"
  alarm_description   = "StatusCheckFailed do worker ${count.index} (2 avaliações de 60s). Ver dashboard ${local.name_prefix}-dashboard-infrastructure."
  namespace           = "AWS/EC2"
  metric_name         = "StatusCheckFailed"
  dimensions          = { InstanceId = aws_instance.worker[count.index].id }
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
# Dashboards e consultas salvas
###############################################################################

locals {
  log_group_name = aws_cloudwatch_log_group.k3s.name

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
