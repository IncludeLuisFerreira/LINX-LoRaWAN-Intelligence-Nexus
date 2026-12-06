# Observabilidade — CloudWatch, SNS e alarmes

###############################################################################
# CloudWatch — log group, SNS e filtro de erros
###############################################################################

resource "aws_cloudwatch_log_group" "k3s" {
  name              = "/linx/k3s/containers"
  retention_in_days = var.log_retention_days

  tags = {
    Name = "linx-k3s-containers"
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

resource "aws_cloudwatch_log_metric_filter" "errors" {
  name           = "${local.name_prefix}-errors"
  log_group_name = aws_cloudwatch_log_group.k3s.name
  pattern        = "{ $.level = \"ERROR\" || $.level = \"CRITICAL\" }"

  metric_transformation {
    name          = "ErrorCount"
    namespace     = "LINX/Logs"
    value         = "1"
    default_value = "0"
    unit          = "Count"
  }
}

###############################################################################
# Alarmes CloudWatch
###############################################################################

resource "aws_cloudwatch_metric_alarm" "master_cpu" {
  alarm_name          = "${local.name_prefix}-master-cpu-high"
  alarm_description   = "CPU do master K3s acima de ${var.cpu_alarm_threshold}% por 10 minutos."
  namespace           = "AWS/EC2"
  metric_name         = "CPUUtilization"
  dimensions          = { InstanceId = aws_instance.master.id }
  statistic           = "Average"
  period              = 300
  evaluation_periods  = 2
  threshold           = var.cpu_alarm_threshold
  comparison_operator = "GreaterThanThreshold"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]
}

resource "aws_cloudwatch_metric_alarm" "worker_cpu" {
  count = var.node_count

  alarm_name          = "${local.name_prefix}-worker-${count.index}-cpu-high"
  alarm_description   = "CPU do worker ${count.index} acima de ${var.cpu_alarm_threshold}% por 10 minutos."
  namespace           = "AWS/EC2"
  metric_name         = "CPUUtilization"
  dimensions          = { InstanceId = aws_instance.worker[count.index].id }
  statistic           = "Average"
  period              = 300
  evaluation_periods  = 2
  threshold           = var.cpu_alarm_threshold
  comparison_operator = "GreaterThanThreshold"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]
}

resource "aws_cloudwatch_metric_alarm" "master_status_check" {
  alarm_name          = "${local.name_prefix}-master-status-check-failed"
  alarm_description   = "StatusCheckFailed do master K3s (2 avaliações de 60s)."
  namespace           = "AWS/EC2"
  metric_name         = "StatusCheckFailed"
  dimensions          = { InstanceId = aws_instance.master.id }
  statistic           = "Maximum"
  period              = 60
  evaluation_periods  = 2
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]
}

resource "aws_cloudwatch_metric_alarm" "worker_status_check" {
  count = var.node_count

  alarm_name          = "${local.name_prefix}-worker-${count.index}-status-check-failed"
  alarm_description   = "StatusCheckFailed do worker ${count.index} (2 avaliações de 60s)."
  namespace           = "AWS/EC2"
  metric_name         = "StatusCheckFailed"
  dimensions          = { InstanceId = aws_instance.worker[count.index].id }
  statistic           = "Maximum"
  period              = 60
  evaluation_periods  = 2
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  ok_actions          = [aws_sns_topic.alerts.arn]
}

resource "aws_cloudwatch_metric_alarm" "log_errors" {
  alarm_name          = "${local.name_prefix}-log-errors"
  alarm_description   = "5 ou mais logs ERROR/CRITICAL em 5 minutos (Fluent Bit envia ao CloudWatch)."
  namespace           = "LINX/Logs"
  metric_name         = "ErrorCount"
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 5
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
}

resource "aws_cloudwatch_metric_alarm" "alb_target_5xx" {
  count = var.enable_alb ? 1 : 0

  alarm_name          = "${local.name_prefix}-alb-target-5xx"
  alarm_description   = "5 ou mais respostas 5XX do target group do ALB em 5 minutos."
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
}

resource "aws_cloudwatch_metric_alarm" "alb_unhealthy_hosts" {
  count = var.enable_alb ? 1 : 0

  alarm_name        = "${local.name_prefix}-alb-unhealthy-hosts"
  alarm_description = "Pelo menos um target do ALB em estado unhealthy."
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
}
