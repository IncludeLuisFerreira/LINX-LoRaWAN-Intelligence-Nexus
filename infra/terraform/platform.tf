# Plataforma (SPA) — CloudFront -> ALB:8080 -> frontend (NodePort 30081)
#
# O site institucional continua na distribuição de web_site.tf, com /api/*
# no identity_api. A SPA usa um listener dedicado (8080) para não alterar o
# listener 80 existente nem o comportamento com/sem certificado ACM.

resource "aws_lb_target_group" "frontend" {
  count = var.enable_alb ? 1 : 0

  name        = "${local.name_prefix}-frontend-tg"
  port        = 30081
  protocol    = "HTTP"
  target_type = "instance"
  vpc_id      = aws_vpc.k3s.id

  health_check {
    enabled             = true
    path                = "/"
    protocol            = "HTTP"
    matcher             = "200"
    interval            = 30
    timeout             = 5
    healthy_threshold   = 2
    unhealthy_threshold = 3
  }

  tags = {
    Name = "${local.name_prefix}-frontend-tg"
  }
}

resource "aws_lb_target_group_attachment" "frontend_nodes" {
  for_each = var.enable_alb ? local.alb_targets : {}

  target_group_arn = aws_lb_target_group.frontend[0].arn
  target_id        = each.value
  port             = 30081
}

resource "random_password" "origin_verify" {
  count   = var.enable_alb ? 1 : 0
  length  = 32
  special = false
}

# Listener dedicado ao CloudFront da plataforma. O frontend serve a SPA e o
# path /api/* vai direto ao identity_api. O listener só encaminha requisições
# com o header secreto injetado pelo CloudFront desta distribuição; a prefix
# list sozinha não distingue outra distribuição CloudFront.
resource "aws_lb_listener" "platform_http" {
  count = var.enable_alb ? 1 : 0

  load_balancer_arn = aws_lb.this[0].arn
  port              = 8080
  protocol          = "HTTP"

  default_action {
    type = "fixed-response"

    fixed_response {
      content_type = "text/plain"
      message_body = "Forbidden"
      status_code  = "403"
    }
  }
}

resource "aws_lb_listener_rule" "platform_api" {
  count = var.enable_alb ? 1 : 0

  listener_arn = aws_lb_listener.platform_http[0].arn
  priority     = 10

  action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.identity_api[0].arn
  }

  condition {
    path_pattern {
      values = ["/api/*"]
    }
  }

  condition {
    http_header {
      http_header_name = "X-Origin-Verify"
      values           = [random_password.origin_verify[0].result]
    }
  }
}

resource "aws_lb_listener_rule" "platform_frontend" {
  count = var.enable_alb ? 1 : 0

  listener_arn = aws_lb_listener.platform_http[0].arn
  priority     = 20

  action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.frontend[0].arn
  }

  condition {
    http_header {
      http_header_name = "X-Origin-Verify"
      values           = [random_password.origin_verify[0].result]
    }
  }
}

resource "aws_security_group_rule" "alb_to_nodes_frontend" {
  count = var.enable_alb ? 1 : 0

  type                     = "ingress"
  description              = "ALB to NodePort 30081 (frontend)"
  from_port                = 30081
  to_port                  = 30081
  protocol                 = "tcp"
  security_group_id        = aws_security_group.k3s.id
  source_security_group_id = aws_security_group.alb[0].id
}

resource "aws_security_group_rule" "cloudfront_to_alb_platform" {
  count = var.enable_alb ? 1 : 0

  type              = "ingress"
  description       = "CloudFront to ALB HTTP 8080 (platform)"
  from_port         = 8080
  to_port           = 8080
  protocol          = "tcp"
  security_group_id = aws_security_group.alb[0].id
  prefix_list_ids   = [data.aws_ec2_managed_prefix_list.cloudfront[0].id]
}

resource "aws_cloudfront_distribution" "platform" {
  count = var.enable_alb ? 1 : 0

  enabled             = true
  is_ipv6_enabled     = true
  default_root_object = "index.html"

  origin {
    domain_name = aws_lb.this[0].dns_name
    origin_id   = "alb-platform"

    custom_header {
      name  = "X-Origin-Verify"
      value = random_password.origin_verify[0].result
    }

    custom_origin_config {
      http_port  = 8080
      https_port = 443
      # O listener 8080 é HTTP interno; o TLS termina no CloudFront.
      origin_protocol_policy = "http-only"
      origin_ssl_protocols   = ["TLSv1.2"]
    }
  }

  # Assets do Vite têm hash no nome: cache longo reduz latência, custo de
  # transferência e carga no ALB. Rotas do SPA e /api/* continuam sem cache.
  ordered_cache_behavior {
    path_pattern           = "/assets/*"
    target_origin_id       = "alb-platform"
    viewer_protocol_policy = "redirect-to-https"
    allowed_methods        = ["GET", "HEAD", "OPTIONS"]
    cached_methods         = ["GET", "HEAD"]
    cache_policy_id        = data.aws_cloudfront_cache_policy.optimized.id
    compress               = true
  }

  default_cache_behavior {
    target_origin_id         = "alb-platform"
    viewer_protocol_policy   = "redirect-to-https"
    allowed_methods          = ["GET", "HEAD", "OPTIONS", "PUT", "POST", "PATCH", "DELETE"]
    cached_methods           = ["GET", "HEAD"]
    cache_policy_id          = data.aws_cloudfront_cache_policy.disabled.id
    origin_request_policy_id = data.aws_cloudfront_origin_request_policy.all_viewer.id
    compress                 = true
  }

  restrictions {
    geo_restriction {
      restriction_type = "none"
    }
  }

  viewer_certificate {
    cloudfront_default_certificate = true
  }

  tags = {
    Name = "${local.name_prefix}-platform-cdn"
  }
}

output "platform_cloudfront_url" {
  description = "URL HTTPS da SPA da plataforma (null quando enable_alb = false)."
  value = try(
    "https://${aws_cloudfront_distribution.platform[0].domain_name}",
    null,
  )
}

output "platform_cloudfront_distribution_id" {
  description = "ID da distribuição CloudFront da plataforma."
  value       = one(aws_cloudfront_distribution.platform[*].id)
}
