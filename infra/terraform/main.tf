###############################################################################
# Terraform — Cluster K3s leve na AWS (project: Lynx)
# Região padrão: us-east-2 | Backend remoto S3 com lock nativo (use_lockfile)
#
# Recursos: VPC com 2 subnets públicas, master + workers K3s, IAM de menor
# privilégio, token no SSM, CloudWatch (logs/alarmes/SNS) e ALB opt-in.
###############################################################################

terraform {
  # use_lockfile existe a partir do Terraform 1.10.
  required_version = ">= 1.10.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.0"
    }
  }

  backend "s3" {
    bucket       = "linx-k3s-tfstate" # nome globalmente único (ver README)
    key          = "terraform.tfstate"
    region       = "us-east-2"
    use_lockfile = true # lock nativo no S3 (sem DynamoDB)
  }
}

provider "aws" {
  region  = var.aws_region
  profile = var.aws_profile

  default_tags {
    tags = {
      Project     = "linx"
      Environment = var.environment
      ManagedBy   = "terraform"
    }
  }
}

###############################################################################
# Variáveis
###############################################################################

variable "aws_region" {
  description = "Região AWS onde os recursos regionais são criados."
  type        = string
  default     = "us-east-2"
}

variable "aws_profile" {
  description = "Profile do AWS CLI usado pelo provider."
  type        = string
  default     = "linx-dev"
}

variable "environment" {
  description = "Nome do ambiente, usado em tags e nomes de recursos."
  type        = string
  default     = "dev"

  validation {
    condition     = can(regex("^[a-z0-9-]{1,12}$", var.environment))
    error_message = "environment deve ter até 12 caracteres: letras minúsculas, números e hífen."
  }
}

variable "key_name" {
  description = "Nome do EC2 Key Pair já existente no Sandbox (para SSH)."
  type        = string
}

variable "node_count" {
  description = "Número de workers."
  type        = number
  default     = 2
}

variable "master_instance_type" {
  description = "Tipo da instância master. t3.small é free-tier eligible no plano FREE."
  type        = string
  default     = "t3.small"
}

variable "ssh_cidr" {
  description = "CIDR obrigatório liberado para SSH (porta 22). Use o seu IP /32; 0.0.0.0/0 e ::/0 são rejeitados."
  type        = string

  validation {
    condition = (
      can(cidrnetmask(var.ssh_cidr)) &&
      var.ssh_cidr != "0.0.0.0/0" &&
      var.ssh_cidr != "::/0"
    )
    error_message = "ssh_cidr deve ser um CIDR IPv4 válido e não pode ser 0.0.0.0/0 nem ::/0. Use, por exemplo, 203.0.113.10/32."
  }
}

variable "nodeport_enabled" {
  description = "Se true, libera a faixa NodePort 30000-32767 no SG do cluster a partir de ssh_cidr. Default false."
  type        = bool
  default     = false
}

variable "log_retention_days" {
  description = "Retenção do CloudWatch Log Group /linx/k3s/containers, em dias."
  type        = number
  default     = 7

  validation {
    condition = contains(
      [0, 1, 3, 5, 7, 14, 30, 60, 90, 120, 150, 180, 365, 400, 545, 731, 1096, 1827, 2192, 2557, 2922, 3288, 3653],
      var.log_retention_days
    )
    error_message = "log_retention_days precisa ser um dos valores aceitos pelo CloudWatch Logs (ex.: 7, 14, 30, 90, 365) ou 0 para nunca expirar."
  }
}

variable "alert_email" {
  description = "E-mail opcional para assinar o tópico SNS de alarmes. Vazio desativa a subscription."
  type        = string
  default     = ""
}

variable "cpu_alarm_threshold" {
  description = "Limite de CPU (percentual) para os alarmes do master e dos workers."
  type        = number
  default     = 80
}

variable "enable_alb" {
  description = "Habilita o ALB público (opt-in; gera custo). Requer o overlay nodeport aplicado; master e workers são registrados como targets."
  type        = bool
  default     = false
}

variable "alb_certificate_arn" {
  description = "ARN de certificado ACM para HTTPS no ALB. Vazio mantém apenas HTTP (forward) na porta 80."
  type        = string
  default     = ""

  validation {
    condition = (
      var.alb_certificate_arn == "" ||
      can(regex("^arn:aws[a-z-]*:acm:[a-z0-9-]+:[0-9]{12}:certificate/.+$", var.alb_certificate_arn))
    )
    error_message = "alb_certificate_arn deve ser vazio ou um ARN de certificado ACM válido."
  }
}

variable "alb_ingress_cidr" {
  description = "CIDR liberado para HTTP/HTTPS no ALB. Vazio usa ssh_cidr como fallback."
  type        = string
  default     = ""

  validation {
    condition     = var.alb_ingress_cidr == "" || can(cidrnetmask(var.alb_ingress_cidr))
    error_message = "alb_ingress_cidr deve ser vazio ou um CIDR IPv4 válido."
  }
}

variable "linx_app_secrets_parameter_name" {
  description = "Nome do parâmetro SSM opcional com os segredos da aplicação em formato env-file (KEY=value)."
  type        = string
  default     = "/linx/app-secrets"

  validation {
    condition     = startswith(var.linx_app_secrets_parameter_name, "/")
    error_message = "linx_app_secrets_parameter_name deve começar com '/' (ex.: /linx/app-secrets)."
  }
}

variable "linx_app_secrets_env" {
  description = "Conteúdo do parâmetro SSM /linx/app-secrets (env-file KEY=value). Sensível; vazio não cria o parâmetro."
  type        = string
  default     = ""
  sensitive   = true

  validation {
    condition     = length(var.linx_app_secrets_env) <= 4096
    error_message = "linx_app_secrets_env excede o limite de 4 KiB do tier Standard do SSM Parameter Store."
  }
}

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
  # master. Registre master + workers no target group, sem duplicar targets.
  alb_targets = merge(
    { master = aws_instance.master.id },
    {
      for index in range(var.node_count) :
      "worker-${index}" => aws_instance.worker[index].id
    }
  )
}

data "aws_caller_identity" "current" {}

data "aws_availability_zones" "available" {
  state = "available"
}

data "aws_kms_alias" "ssm" {
  name = "alias/aws/ssm"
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

###############################################################################
# Token do cluster — gerado automaticamente e publicado no SSM
###############################################################################

resource "random_password" "k3s_token" {
  length  = 64
  special = false
}

resource "aws_ssm_parameter" "k3s_token" {
  name        = "/linx/k3s/token"
  description = "Token do cluster K3s consumido pelos nós via instance profile."
  type        = "SecureString"
  value       = random_password.k3s_token.result
  key_id      = data.aws_kms_alias.ssm.target_key_arn
  tier        = "Standard"

  tags = {
    Name = "linx-k3s-token"
  }
}

# Parâmetro opcional com os segredos da aplicação (env-file). Só é criado
# quando linx_app_secrets_env é informado; nunca versione o conteúdo.
resource "aws_ssm_parameter" "app_secrets" {
  count = var.linx_app_secrets_env != "" ? 1 : 0

  name        = var.linx_app_secrets_parameter_name
  description = "Segredos da aplicação LINX em formato env-file (KEY=value). Nunca versionar."
  type        = "SecureString"
  value       = var.linx_app_secrets_env
  key_id      = data.aws_kms_alias.ssm.target_key_arn
  tier        = "Standard"

  tags = {
    Name = "linx-app-secrets"
  }
}

###############################################################################
# Network — VPC com duas subnets públicas (ALB exige 2 AZs)
#
# Sem NAT/private subnets por custo: os nós ficam em subnet pública e o egress
# usa o IGW. Workloads continuam na primeira AZ disponível da região; a segunda
# AZ existe para o ALB (que exige duas). As AZs são derivadas da região para
# não quebrar o apply ao trocar aws_region. Ver trade-offs no README.
###############################################################################

resource "aws_vpc" "k3s" {
  cidr_block           = "10.0.0.0/16"
  enable_dns_support   = true
  enable_dns_hostnames = true

  tags = {
    Name = "k3s-vpc"
  }
}

resource "aws_subnet" "public" {
  vpc_id                  = aws_vpc.k3s.id
  cidr_block              = "10.0.1.0/24"
  availability_zone       = data.aws_availability_zones.available.names[0]
  map_public_ip_on_launch = true

  tags = {
    Name = "k3s-public-subnet-a"
  }
}

resource "aws_subnet" "public_b" {
  vpc_id                  = aws_vpc.k3s.id
  cidr_block              = "10.0.2.0/24"
  availability_zone       = data.aws_availability_zones.available.names[1]
  map_public_ip_on_launch = true

  tags = {
    Name = "k3s-public-subnet-b"
  }
}

resource "aws_internet_gateway" "k3s" {
  vpc_id = aws_vpc.k3s.id

  tags = {
    Name = "k3s-igw"
  }
}

resource "aws_route_table" "public" {
  vpc_id = aws_vpc.k3s.id

  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.k3s.id
  }

  tags = {
    Name = "k3s-public-rt"
  }
}

resource "aws_route_table_association" "public" {
  subnet_id      = aws_subnet.public.id
  route_table_id = aws_route_table.public.id
}

resource "aws_route_table_association" "public_b" {
  subnet_id      = aws_subnet.public_b.id
  route_table_id = aws_route_table.public.id
}

###############################################################################
# Security Group do cluster
###############################################################################

resource "aws_security_group" "k3s" {
  name        = "k3s-cluster-sg"
  description = "SG para o cluster K3s"
  vpc_id      = aws_vpc.k3s.id

  # Tráfego interno entre nós (auto-referência, todas as portas).
  ingress {
    description = "All traffic internal cluster nodes"
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    self        = true
  }

  # SSH — ssh_cidr é obrigatório e validado (não aceita 0.0.0.0/0).
  ingress {
    description = "SSH"
    from_port   = 22
    to_port     = 22
    protocol    = "tcp"
    cidr_blocks = [var.ssh_cidr]
  }

  # API do K3s (agent -> server) dentro da VPC.
  # Restrito ao CIDR da VPC: o acesso externo e via SSH, nao via 6443.
  ingress {
    description = "K3s API inside VPC"
    from_port   = 6443
    to_port     = 6443
    protocol    = "tcp"
    cidr_blocks = [aws_vpc.k3s.cidr_block]
  }

  # NodePort público é opt-in: evita expor 30000-32767 por padrão.
  dynamic "ingress" {
    for_each = var.nodeport_enabled ? [1] : []

    content {
      description = "NodePort range (opt-in)"
      from_port   = 30000
      to_port     = 32767
      protocol    = "tcp"
      cidr_blocks = [var.ssh_cidr]
    }
  }

  # Egress total.
  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }

  tags = {
    Name = "k3s-cluster-sg"
  }
}

# ALB -> NodePort 30080 nos nós (identity-api via overlay nodeport).
resource "aws_security_group_rule" "alb_to_nodes" {
  count = var.enable_alb ? 1 : 0

  type                     = "ingress"
  description              = "ALB to NodePort 30080"
  from_port                = 30080
  to_port                  = 30080
  protocol                 = "tcp"
  security_group_id        = aws_security_group.k3s.id
  source_security_group_id = aws_security_group.alb[0].id
}

resource "aws_security_group" "alb" {
  count = var.enable_alb ? 1 : 0

  name        = "${local.name_prefix}-alb-sg"
  description = "SG do ALB publico do LINX"
  vpc_id      = aws_vpc.k3s.id

  ingress {
    description = "HTTP from allowed CIDRs"
    from_port   = 80
    to_port     = 80
    protocol    = "tcp"
    cidr_blocks = [local.alb_ingress_cidr]
  }

  dynamic "ingress" {
    for_each = var.alb_certificate_arn != "" ? [1] : []

    content {
      description = "HTTPS from allowed CIDRs"
      from_port   = 443
      to_port     = 443
      protocol    = "tcp"
      cidr_blocks = [local.alb_ingress_cidr]
    }
  }

  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }

  tags = {
    Name = "${local.name_prefix}-alb-sg"
  }
}

###############################################################################
# IAM — role/instance profile de menor privilégio para os nós
###############################################################################

resource "aws_iam_role" "k3s_node" {
  name        = "linx-k3s-node"
  description = "Role dos nos K3s: logs/metricas CloudWatch, leitura do token/segredos no SSM e decrypt via alias/aws/ssm."

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Action = "sts:AssumeRole"
        Principal = {
          Service = "ec2.amazonaws.com"
        }
      }
    ]
  })

  tags = {
    Name = "linx-k3s-node"
  }
}

resource "aws_iam_role_policy" "k3s_node" {
  name = "linx-k3s-node"
  role = aws_iam_role.k3s_node.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "K3sContainerLogs"
        Effect = "Allow"
        Action = [
          "logs:CreateLogStream",
          "logs:PutLogEvents",
          "logs:DescribeLogStreams",
        ]
        Resource = [
          aws_cloudwatch_log_group.k3s.arn,
          "${aws_cloudwatch_log_group.k3s.arn}:*",
        ]
      },
      {
        Sid      = "DescribeLogGroups"
        Effect   = "Allow"
        Action   = "logs:DescribeLogGroups"
        Resource = "*"
      },
      {
        Sid      = "CloudWatchMetrics"
        Effect   = "Allow"
        Action   = "cloudwatch:PutMetricData"
        Resource = "*"
      },
      {
        Sid    = "ReadLinxParameters"
        Effect = "Allow"
        Action = [
          "ssm:GetParameter",
          "ssm:GetParameters",
        ]
        Resource = local.ssm_parameter_arns
      },
      {
        Sid      = "DecryptSsmSecureStrings"
        Effect   = "Allow"
        Action   = "kms:Decrypt"
        Resource = data.aws_kms_alias.ssm.target_key_arn
      },
    ]
  })
}

resource "aws_iam_instance_profile" "k3s_node" {
  name = "linx-k3s-node"
  role = aws_iam_role.k3s_node.name

  tags = {
    Name = "linx-k3s-node"
  }
}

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

###############################################################################
# EC2 — Master (K3s server)
###############################################################################

resource "aws_instance" "master" {
  ami                         = data.aws_ami.ubuntu.id
  instance_type               = var.master_instance_type
  subnet_id                   = aws_subnet.public.id
  vpc_security_group_ids      = [aws_security_group.k3s.id]
  key_name                    = var.key_name
  iam_instance_profile        = aws_iam_instance_profile.k3s_node.name
  associate_public_ip_address = true
  user_data_replace_on_change = true

  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required"
    http_put_response_hop_limit = 2
  }

  root_block_device {
    encrypted   = true # usa a chave AWS-managed alias/aws/ebs
    volume_type = "gp3"
    volume_size = 20
  }

  user_data = templatefile("${path.module}/templates/k3s-master.sh.tftpl", {
    k3s_token_parameter = aws_ssm_parameter.k3s_token.name
    aws_region          = var.aws_region
  })

  depends_on = [
    aws_iam_role_policy.k3s_node,
    aws_ssm_parameter.k3s_token,
  ]

  tags = {
    Name = "k3s-master"
    Role = "server"
  }
}

###############################################################################
# EC2 — Workers (K3s agents)
###############################################################################

resource "aws_instance" "worker" {
  count                       = var.node_count
  ami                         = data.aws_ami.ubuntu.id
  instance_type               = "t3.small"
  subnet_id                   = aws_subnet.public.id
  vpc_security_group_ids      = [aws_security_group.k3s.id]
  key_name                    = var.key_name
  iam_instance_profile        = aws_iam_instance_profile.k3s_node.name
  associate_public_ip_address = true
  user_data_replace_on_change = true

  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required"
    http_put_response_hop_limit = 2
  }

  root_block_device {
    encrypted   = true # usa a chave AWS-managed alias/aws/ebs
    volume_type = "gp3"
    volume_size = 20
  }

  user_data = templatefile("${path.module}/templates/k3s-worker.sh.tftpl", {
    k3s_token_parameter = aws_ssm_parameter.k3s_token.name
    aws_region          = var.aws_region
    master_private_ip   = aws_instance.master.private_ip
  })

  depends_on = [
    aws_iam_role_policy.k3s_node,
    aws_instance.master,
  ]

  tags = {
    Name = "k3s-worker-${count.index}"
    Role = "agent"
  }
}

###############################################################################
# ALB opt-in — identity-api via NodePort 30080 (overlay nodeport)
###############################################################################

resource "aws_lb" "this" {
  count = var.enable_alb ? 1 : 0

  name               = "${local.name_prefix}-alb"
  internal           = false
  load_balancer_type = "application"
  security_groups    = [aws_security_group.alb[0].id]
  subnets            = [aws_subnet.public.id, aws_subnet.public_b.id]

  # Boa prática: descarta headers inválidos antes de encaminhar ao target.
  drop_invalid_header_fields = true

  tags = {
    Name = "${local.name_prefix}-alb"
  }
}

resource "aws_lb_target_group" "identity_api" {
  count = var.enable_alb ? 1 : 0

  name        = "${local.name_prefix}-tg"
  port        = 30080
  protocol    = "HTTP"
  target_type = "instance"
  vpc_id      = aws_vpc.k3s.id

  health_check {
    enabled             = true
    path                = "/health"
    protocol            = "HTTP"
    matcher             = "200"
    interval            = 30
    timeout             = 5
    healthy_threshold   = 2
    unhealthy_threshold = 3
  }

  tags = {
    Name = "${local.name_prefix}-tg"
  }
}

resource "aws_lb_target_group_attachment" "nodes" {
  for_each = var.enable_alb ? local.alb_targets : {}

  target_group_arn = aws_lb_target_group.identity_api[0].arn
  target_id        = each.value
  port             = 30080
}

# HTTP 80 sem certificado: encaminha direto para o target group.
resource "aws_lb_listener" "http_forward" {
  count = (var.enable_alb && var.alb_certificate_arn == "") ? 1 : 0

  load_balancer_arn = aws_lb.this[0].arn
  port              = 80
  protocol          = "HTTP"

  default_action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.identity_api[0].arn
  }
}

# HTTP 80 com certificado: redireciona 301 para HTTPS 443.
resource "aws_lb_listener" "http_redirect" {
  count = (var.enable_alb && var.alb_certificate_arn != "") ? 1 : 0

  load_balancer_arn = aws_lb.this[0].arn
  port              = 80
  protocol          = "HTTP"

  default_action {
    type = "redirect"

    redirect {
      port        = "443"
      protocol    = "HTTPS"
      status_code = "HTTP_301"
    }
  }
}

# HTTPS 443 só existe quando há certificado ACM.
resource "aws_lb_listener" "https" {
  count = (var.enable_alb && var.alb_certificate_arn != "") ? 1 : 0

  load_balancer_arn = aws_lb.this[0].arn
  port              = 443
  protocol          = "HTTPS"
  ssl_policy        = "ELBSecurityPolicy-TLS13-1-2-2021-06"
  certificate_arn   = var.alb_certificate_arn

  default_action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.identity_api[0].arn
  }
}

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

output "worker_private_ips" {
  description = "IPs privados dos Workers."
  value       = aws_instance.worker[*].private_ip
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
