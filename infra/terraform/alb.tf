# ALB opt-in — load balancer, target group e listeners

###############################################################################
# ALB opt-in — identity-api via NodePort 30080 (overlay nodeport)
###############################################################################

resource "aws_lb" "this" {
  count = var.enable_alb ? 1 : 0

  name               = "${local.name_prefix}-alb"
  internal           = false
  load_balancer_type = "application"
  security_groups    = [aws_security_group.alb[0].id]
  subnets            = [aws_subnet.public.id, aws_subnet.public_b.id, aws_subnet.public_c.id]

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

# HTTP 80 com certificado: redireciona 301 para HTTPS 443, exceto /api/*.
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

# CloudFront -> ALB usa HTTP 80 (origin-facing) e precisa de forward sem
# redirect mesmo quando o ALB tem certificado ACM para os demais clientes.
resource "aws_lb_listener_rule" "cloudfront_api_http" {
  count = (var.enable_alb && var.alb_certificate_arn != "") ? 1 : 0

  listener_arn = aws_lb_listener.http_redirect[0].arn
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
