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
