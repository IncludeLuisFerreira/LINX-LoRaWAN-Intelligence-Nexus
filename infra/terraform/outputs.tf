# Outputs — valores exportados pelo Terraform

###############################################################################
# Outputs
###############################################################################

output "master_public_ip" {
  description = "IP público da instância Master."
  value       = aws_instance.master.public_ip
}

output "ssh_command" {
  description = "Comando SSH pronto para o Master."
  value       = "ssh -i ~/.ssh/${var.key_name}.pem ubuntu@${aws_instance.master.public_ip}"
}

output "worker_asg_name" {
  description = "Nome do Auto Scaling Group dos workers K3s (multi-AZ)."
  value       = aws_autoscaling_group.worker.name
}

output "private_subnet_ids" {
  description = "Subnets privadas (RDS) nas 3 AZs."
  value       = aws_subnet.private[*].id
}

output "nat_gateway_id" {
  description = "NAT Gateway único de egress das subnets privadas (SPOF declarado)."
  value       = aws_nat_gateway.nat.id
}

output "rds_endpoint" {
  description = "Endpoint do RDS Multi-AZ (aplicar somente após o gate do ADR 0005)."
  value       = aws_db_instance.postgres.endpoint
}

output "rds_address" {
  description = "Host DNS do RDS PostgreSQL."
  value       = aws_db_instance.postgres.address
}

output "rds_port" {
  description = "Porta TCP do RDS PostgreSQL."
  value       = aws_db_instance.postgres.port
}

output "rds_db_subnet_group_name" {
  description = "DB subnet group privado do RDS."
  value       = aws_db_subnet_group.rds.name
}

output "ebs_csi_policy_arn" {
  description = "ARN da policy IAM do AWS EBS CSI driver."
  value       = aws_iam_policy.ebs_csi.arn
}

output "k3s_token" {
  description = "Token do cluster K3s (sensível; também disponível em /linx/k3s/token no SSM)."
  value       = random_password.k3s_token.result
  sensitive   = true
}

output "ssm_k3s_token_name" {
  description = "Nome do parâmetro SSM SecureString com o token do K3s."
  value       = aws_ssm_parameter.k3s_token.name
}

output "cloudwatch_log_group_name" {
  description = "Log Group do CloudWatch para logs de containers."
  value       = aws_cloudwatch_log_group.k3s.name
}

output "cloudwatch_dashboard_urls" {
  description = "URLs dos dashboards CloudWatch por domínio."
  value = {
    overview       = "https://${var.aws_region}.console.aws.amazon.com/cloudwatch/home?region=${var.aws_region}#dashboards:name=${aws_cloudwatch_dashboard.overview.dashboard_name}"
    application    = "https://${var.aws_region}.console.aws.amazon.com/cloudwatch/home?region=${var.aws_region}#dashboards:name=${aws_cloudwatch_dashboard.application.dashboard_name}"
    infrastructure = "https://${var.aws_region}.console.aws.amazon.com/cloudwatch/home?region=${var.aws_region}#dashboards:name=${aws_cloudwatch_dashboard.infrastructure.dashboard_name}"
    observability  = "https://${var.aws_region}.console.aws.amazon.com/cloudwatch/home?region=${var.aws_region}#dashboards:name=${aws_cloudwatch_dashboard.observability.dashboard_name}"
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

output "sns_alerts_topic_arn" {
  description = "ARN do tópico SNS que recebe os alarmes do cluster."
  value       = aws_sns_topic.alerts.arn
}

output "alb_dns_name" {
  description = "DNS público do ALB (null quando enable_alb = false)."
  value       = one(aws_lb.this[*].dns_name)
}

output "alb_https_enabled" {
  description = "true quando o ALB está habilitado e há certificado ACM configurado."
  value       = var.enable_alb && var.alb_certificate_arn != ""
}

output "backup_bucket_name" {
  description = "Bucket S3 dos dumps diários do PostgreSQL (issue #107)."
  value       = aws_s3_bucket.backups.bucket
}
