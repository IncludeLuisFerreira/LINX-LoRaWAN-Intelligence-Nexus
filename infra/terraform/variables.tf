# Variáveis — inputs do Terraform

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
  description = "Retenção do CloudWatch Log Group /linx/<environment>/k3s/containers, em dias."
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
