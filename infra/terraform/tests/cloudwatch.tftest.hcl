mock_provider "aws" {
  mock_resource "aws_sns_topic" {
    defaults = {
      arn = "arn:aws:sns:us-east-2:123456789012:linx-dev-alerts"
    }
  }

  mock_resource "aws_iam_policy" {
    defaults = {
      arn = "arn:aws:iam::123456789012:policy/linx-ebs-csi"
    }
  }

  mock_resource "aws_launch_template" {
    defaults = {
      id = "lt-0123456789abcdef0"
    }
  }

  mock_resource "aws_lb" {
    defaults = {
      arn        = "arn:aws:elasticloadbalancing:us-east-2:123456789012:loadbalancer/app/linx-dev-alb/1234567890abcdef"
      arn_suffix = "app/linx-dev-alb/1234567890abcdef"
    }
  }

  mock_resource "aws_lb_target_group" {
    defaults = {
      arn        = "arn:aws:elasticloadbalancing:us-east-2:123456789012:targetgroup/linx-dev-tg/1234567890abcdef"
      arn_suffix = "targetgroup/linx-dev-tg/1234567890abcdef"
    }
  }

  mock_resource "aws_lb_listener" {
    defaults = {
      arn = "arn:aws:elasticloadbalancing:us-east-2:123456789012:listener/app/linx-dev-alb/1234567890abcdef/abcdef1234567890"
    }
  }

  mock_resource "aws_cloudfront_function" {
    defaults = {
      arn = "arn:aws:cloudfront::123456789012:function/linx-dev-directory-index"
    }
  }

  mock_data "aws_availability_zones" {
    defaults = {
      names = ["us-east-2a", "us-east-2b", "us-east-2c"]
    }
  }

  mock_data "aws_iam_policy_document" {
    defaults = {
      json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}"
    }
  }
}

variables {
  key_name     = "test-key"
  ssh_cidr     = "203.0.113.10/32"
  rds_password = "test-rds-password-1234"
}

run "alb_disabled" {
  command = apply

  variables {
    enable_alb = false
  }

  assert {
    condition     = length(aws_cloudwatch_dashboard.overview.dashboard_name) > 0
    error_message = "dashboard overview não foi criado"
  }

  assert {
    condition     = !strcontains(aws_cloudwatch_dashboard.overview.dashboard_body, "AWS/ApplicationELB")
    error_message = "dashboard overview não deveria ter widgets de ALB com enable_alb=false"
  }

  assert {
    condition     = !strcontains(aws_cloudwatch_dashboard.infrastructure.dashboard_body, "AWS/ApplicationELB")
    error_message = "dashboard infrastructure não deveria ter widgets de ALB com enable_alb=false"
  }

  assert {
    condition     = aws_cloudwatch_log_group.k3s.name == "/linx/dev/k3s/containers"
    error_message = "log group do ambiente dev deve ser /linx/dev/k3s/containers"
  }

  assert {
    condition     = aws_cloudwatch_log_metric_filter.errors_total.log_group_name == aws_cloudwatch_log_group.k3s.name
    error_message = "filtro errors_total deve apontar para o log group do ambiente"
  }

  assert {
    condition     = aws_cloudwatch_log_metric_filter.errors_by_service.log_group_name == aws_cloudwatch_log_group.k3s.name
    error_message = "filtro errors_by_service deve apontar para o log group do ambiente"
  }

  assert {
    condition     = strcontains(aws_cloudwatch_log_metric_filter.errors_total.pattern, "$.level = \"ERROR\"") && strcontains(aws_cloudwatch_log_metric_filter.errors_total.pattern, "$.level = \"CRITICAL\"")
    error_message = "filtro de erros deve casar ERROR e CRITICAL no campo level"
  }

  assert {
    condition     = aws_cloudwatch_metric_alarm.log_errors.namespace == "LINX/Application" && aws_cloudwatch_metric_alarm.log_errors.metric_name == "LogErrors"
    error_message = "alarme de erros deve usar a métrica LINX/Application/LogErrors"
  }

  assert {
    condition     = toset(aws_cloudwatch_metric_alarm.log_errors.alarm_actions) == toset([aws_sns_topic.alerts.arn]) && toset(aws_cloudwatch_metric_alarm.log_errors.ok_actions) == toset([aws_sns_topic.alerts.arn])
    error_message = "alarme de erros deve notificar o tópico SNS de alertas"
  }

  assert {
    condition     = toset(aws_cloudwatch_query_definition.errors_last_hour.log_group_names) == toset([aws_cloudwatch_log_group.k3s.name])
    error_message = "consultas salvas devem usar o log group do ambiente"
  }
}

run "alb_enabled" {
  command = apply

  variables {
    enable_alb = true
  }

  assert {
    condition     = length(aws_cloudwatch_dashboard.overview.dashboard_name) > 0
    error_message = "dashboard overview não foi criado com ALB"
  }

  assert {
    condition     = strcontains(aws_cloudwatch_dashboard.overview.dashboard_body, "AWS/ApplicationELB")
    error_message = "dashboard overview deveria ter widgets de ALB com enable_alb=true"
  }

  assert {
    condition     = strcontains(aws_cloudwatch_dashboard.infrastructure.dashboard_body, "AWS/ApplicationELB")
    error_message = "dashboard infrastructure deveria ter widgets de ALB com enable_alb=true"
  }
}

run "prod_log_group" {
  command = apply

  variables {
    environment = "prod"
    enable_alb  = false
  }

  assert {
    condition     = aws_cloudwatch_log_group.k3s.name == "/linx/prod/k3s/containers"
    error_message = "log group do ambiente prod deve ser /linx/prod/k3s/containers"
  }

  assert {
    condition     = aws_cloudwatch_log_metric_filter.errors_total.log_group_name == "/linx/prod/k3s/containers" && aws_cloudwatch_log_metric_filter.errors_by_service.log_group_name == "/linx/prod/k3s/containers"
    error_message = "filtros de métrica devem apontar para o log group de prod"
  }

  assert {
    condition     = aws_cloudwatch_metric_alarm.log_errors.alarm_actions == tolist([aws_sns_topic.alerts.arn]) || toset(aws_cloudwatch_metric_alarm.log_errors.alarm_actions) == toset([aws_sns_topic.alerts.arn])
    error_message = "alarme de erros de prod deve notificar o tópico SNS"
  }
}
