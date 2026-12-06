# Segredos — token K3s e parâmetro SSM da aplicação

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
