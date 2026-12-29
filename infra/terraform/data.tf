# Locais e dados — locals, identity, AZs, KMS e AMI

###############################################################################
# Locals e dados
###############################################################################

locals {
  name_prefix = "linx-${var.environment}"

  # ALB usa ssh_cidr quando alb_ingress_cidr não é informado.
  alb_ingress_cidr = var.alb_ingress_cidr != "" ? var.alb_ingress_cidr : var.ssh_cidr

  # A role dos nós recebe acesso ao token e ao parâmetro de segredos da app.
  # O ARN é montado a partir do nome para funcionar também quando o parâmetro
  # é populado manualmente (linx_app_secrets_env vazio).
  app_secrets_parameter_arn = "arn:aws:ssm:${var.aws_region}:${data.aws_caller_identity.current.account_id}:parameter${var.linx_app_secrets_parameter_name}"

  ssm_parameter_arns = distinct([
    aws_ssm_parameter.k3s_token.arn,
    local.app_secrets_parameter_arn,
  ])

  # O K3s server é schedulable por padrão, então o identity-api pode cair no
  # master. O master entra por attachment explícito; os workers entram pelo
  # ASG (target_group_arns), sem duplicar targets.
  alb_targets = {
    master = aws_instance.master.id
  }
}

data "aws_caller_identity" "current" {}

data "aws_availability_zones" "available" {
  state = "available"
}

data "aws_kms_alias" "ssm" {
  name = "alias/aws/ssm"
}

data "aws_kms_alias" "ebs" {
  name = "alias/aws/ebs"
}

# AMI Ubuntu 22.04 LTS (Canonical).
data "aws_ami" "ubuntu" {
  most_recent = true
  owners      = ["099720109477"] # Canonical

  filter {
    name   = "name"
    values = ["ubuntu/images/hvm-ssd/ubuntu-jammy-22.04-amd64-server-*"]
  }

  filter {
    name   = "architecture"
    values = ["x86_64"]
  }

  filter {
    name   = "virtualization-type"
    values = ["hvm"]
  }
}
