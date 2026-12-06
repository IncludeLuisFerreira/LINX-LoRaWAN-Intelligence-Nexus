# Site estático — S3 privado + OAC + CloudFront + API no ALB
#
# Todos os recursos do site dependem de `enable_alb`: o login Cognito usa
# `/api/*` e não há sentido em publicar o site sem a origem da API.

locals {
  site_count = var.enable_alb ? 1 : 0
}

resource "aws_s3_bucket" "frontend" {
  count  = local.site_count
  bucket = "${local.name_prefix}-frontend"

  tags = {
    Name = "${local.name_prefix}-frontend"
  }
}

resource "aws_s3_bucket_public_access_block" "frontend" {
  count  = local.site_count
  bucket = aws_s3_bucket.frontend[0].id

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_cloudfront_origin_access_control" "frontend" {
  count                             = local.site_count
  name                              = "${local.name_prefix}-frontend-oac"
  origin_access_control_origin_type = "s3"
  signing_behavior                  = "always"
  signing_protocol                  = "sigv4"
}

data "aws_iam_policy_document" "frontend_bucket_policy" {
  count = local.site_count

  statement {
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.frontend[0].arn}/*"]

    principals {
      type        = "Service"
      identifiers = ["cloudfront.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "AWS:SourceArn"
      values   = [aws_cloudfront_distribution.frontend[0].arn]
    }
  }
}

resource "aws_s3_bucket_policy" "frontend" {
  count  = local.site_count
  bucket = aws_s3_bucket.frontend[0].id
  policy = data.aws_iam_policy_document.frontend_bucket_policy[0].json
}

# Resolve /about/ e /about para /about/index.html no origin S3.
resource "aws_cloudfront_function" "directory_index" {
  count   = local.site_count
  name    = "${local.name_prefix}-frontend-dir-index"
  runtime = "cloudfront-js-2.0"
  publish = true
  code    = file("${path.module}/functions/directory-index.js")
}

data "aws_cloudfront_cache_policy" "optimized" {
  name = "Managed-CachingOptimized"
}

data "aws_cloudfront_cache_policy" "disabled" {
  name = "Managed-CachingDisabled"
}

data "aws_cloudfront_origin_request_policy" "all_viewer" {
  name = "Managed-AllViewer"
}

resource "aws_cloudfront_distribution" "frontend" {
  count               = local.site_count
  enabled             = true
  is_ipv6_enabled     = true
  default_root_object = "index.html"

  origin {
    domain_name              = aws_s3_bucket.frontend[0].bucket_regional_domain_name
    origin_id                = "s3-frontend"
    origin_access_control_id = aws_cloudfront_origin_access_control.frontend[0].id
  }

  # /api/* vai para o ALB do identity_api (login/callback/sessão).
  dynamic "origin" {
    for_each = var.enable_alb ? [1] : []
    content {
      domain_name = aws_lb.this[0].dns_name
      origin_id   = "alb-identity"

      custom_origin_config {
        http_port  = 80
        https_port = 443
        # O ALB é acessado por HTTP na rede origin-facing do CloudFront. Com
        # certificado ACM, a regra /api/* no listener 80 encaminha sem redirect.
        origin_protocol_policy = "http-only"
        origin_ssl_protocols   = ["TLSv1.2"]
      }
    }
  }

  default_cache_behavior {
    target_origin_id       = "s3-frontend"
    viewer_protocol_policy = "redirect-to-https"
    allowed_methods        = ["GET", "HEAD", "OPTIONS"]
    cached_methods         = ["GET", "HEAD"]
    cache_policy_id        = data.aws_cloudfront_cache_policy.disabled.id
    compress               = true

    function_association {
      event_type   = "viewer-request"
      function_arn = aws_cloudfront_function.directory_index[0].arn
    }
  }

  # Assets com hash podem ficar em cache longo.
  ordered_cache_behavior {
    path_pattern           = "/_astro/*"
    target_origin_id       = "s3-frontend"
    viewer_protocol_policy = "redirect-to-https"
    allowed_methods        = ["GET", "HEAD", "OPTIONS"]
    cached_methods         = ["GET", "HEAD"]
    cache_policy_id        = data.aws_cloudfront_cache_policy.optimized.id
    compress               = true
  }

  dynamic "ordered_cache_behavior" {
    for_each = var.enable_alb ? [1] : []
    content {
      path_pattern             = "/api/*"
      target_origin_id         = "alb-identity"
      viewer_protocol_policy   = "redirect-to-https"
      allowed_methods          = ["GET", "HEAD", "OPTIONS", "PUT", "POST", "PATCH", "DELETE"]
      cached_methods           = ["GET", "HEAD"]
      cache_policy_id          = data.aws_cloudfront_cache_policy.disabled.id
      origin_request_policy_id = data.aws_cloudfront_origin_request_policy.all_viewer.id
      compress                 = true
    }
  }

  restrictions {
    geo_restriction {
      restriction_type = "none"
    }
  }

  # S3/OAC nega objetos ausentes com 403; devolve o 404 do site.
  # Aplicado apenas às rotas estáticas na prática; `/api/*` usa outra origem.
  custom_error_response {
    error_code            = 403
    response_code         = 404
    response_page_path    = "/404.html"
    error_caching_min_ttl = 10
  }

  custom_error_response {
    error_code            = 404
    response_code         = 404
    response_page_path    = "/404.html"
    error_caching_min_ttl = 10
  }

  viewer_certificate {
    cloudfront_default_certificate = true
  }

  tags = {
    Name = "${local.name_prefix}-frontend-cdn"
  }
}

output "frontend_bucket_name" {
  value = one(aws_s3_bucket.frontend[*].bucket)
}

output "frontend_cloudfront_url" {
  value = try(
    "https://${aws_cloudfront_distribution.frontend[0].domain_name}",
    null,
  )
}

output "frontend_cloudfront_distribution_id" {
  description = "ID da distribuição CloudFront (invalidação de cache)."
  value       = one(aws_cloudfront_distribution.frontend[*].id)
}
