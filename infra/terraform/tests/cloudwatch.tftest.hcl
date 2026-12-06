mock_provider "aws" {
  mock_resource "aws_sns_topic" {
    defaults = {
      arn = "arn:aws:sns:us-east-2:123456789012:linx-dev-alerts"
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

  mock_data "aws_availability_zones" {
    defaults = {
      names = ["us-east-2a", "us-east-2b"]
    }
  }
}

variables {
  key_name = "test-key"
  ssh_cidr = "203.0.113.10/32"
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
