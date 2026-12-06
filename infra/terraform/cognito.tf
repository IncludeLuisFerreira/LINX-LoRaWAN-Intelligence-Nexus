# Cognito — user pool, cliente da Hosted UI e domínio OAuth

locals {
  cognito_callback_urls = [
    "http://localhost:4321/api/auth/callback",
    "https://${aws_cloudfront_distribution.frontend.domain_name}/api/auth/callback",
  ]

  cognito_logout_urls = [
    "http://localhost:4321/",
    "https://${aws_cloudfront_distribution.frontend.domain_name}/",
  ]
}

resource "random_id" "cognito_domain" {
  byte_length = 3
}

resource "aws_cognito_user_pool" "app" {
  name = "${local.name_prefix}-users"

  username_attributes      = ["email"]
  auto_verified_attributes = ["email"]

  password_policy {
    minimum_length    = 8
    require_lowercase = true
    require_numbers   = true
    require_symbols   = false
    require_uppercase = true
  }

  tags = {
    Name = "${local.name_prefix}-users"
  }
}

resource "aws_cognito_user_pool_domain" "app" {
  domain       = "${local.name_prefix}-${random_id.cognito_domain.hex}"
  user_pool_id = aws_cognito_user_pool.app.id
}

resource "aws_cognito_user_pool_client" "web" {
  name         = "${local.name_prefix}-web-client"
  user_pool_id = aws_cognito_user_pool.app.id

  generate_secret                      = false
  explicit_auth_flows                  = ["ALLOW_USER_SRP_AUTH", "ALLOW_REFRESH_TOKEN_AUTH"]
  allowed_oauth_flows_user_pool_client = true
  allowed_oauth_flows                  = ["code"]
  allowed_oauth_scopes                 = ["openid", "email", "profile"]
  supported_identity_providers         = ["COGNITO"]
  callback_urls                        = local.cognito_callback_urls
  logout_urls                          = local.cognito_logout_urls

  prevent_user_existence_errors = "ENABLED"
  enable_token_revocation       = true
}

output "cognito_user_pool_id" {
  description = "ID do Cognito User Pool."
  value       = aws_cognito_user_pool.app.id
}

output "cognito_client_id" {
  description = "Client ID público da Hosted UI."
  value       = aws_cognito_user_pool_client.web.id
}

output "cognito_domain" {
  description = "Domínio do Cognito (sem esquema)."
  value       = "${aws_cognito_user_pool_domain.app.domain}.auth.${var.aws_region}.amazoncognito.com"
}

output "cognito_hosted_ui_url" {
  description = "Base HTTPS da Hosted UI do Cognito."
  value       = "https://${aws_cognito_user_pool_domain.app.domain}.auth.${var.aws_region}.amazoncognito.com"
}

output "cognito_issuer" {
  description = "Issuer OIDC do user pool (validação do id_token)."
  value       = "https://cognito-idp.${var.aws_region}.amazonaws.com/${aws_cognito_user_pool.app.id}"
}

output "cognito_callback_urls" {
  description = "Callback URLs registradas no app client."
  value       = local.cognito_callback_urls
}

output "cognito_logout_urls" {
  description = "Logout URLs registradas no app client."
  value       = local.cognito_logout_urls
}
