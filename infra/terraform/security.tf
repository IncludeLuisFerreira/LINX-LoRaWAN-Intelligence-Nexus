# Segurança — security groups do cluster e do ALB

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

data "aws_ec2_managed_prefix_list" "cloudfront" {
  count = var.enable_alb ? 1 : 0
  name  = "com.amazonaws.global.cloudfront.origin-facing"
}

# CloudFront -> ALB (site estático chama /api/*).
resource "aws_security_group_rule" "cloudfront_to_alb_http" {
  count = var.enable_alb ? 1 : 0

  type              = "ingress"
  description       = "CloudFront to ALB HTTP"
  from_port         = 80
  to_port           = 80
  protocol          = "tcp"
  security_group_id = aws_security_group.alb[0].id
  prefix_list_ids   = [data.aws_ec2_managed_prefix_list.cloudfront[0].id]
}

resource "aws_security_group_rule" "cloudfront_to_alb_https" {
  count = (var.enable_alb && var.alb_certificate_arn != "") ? 1 : 0

  type              = "ingress"
  description       = "CloudFront to ALB HTTPS"
  from_port         = 443
  to_port           = 443
  protocol          = "tcp"
  security_group_id = aws_security_group.alb[0].id
  prefix_list_ids   = [data.aws_ec2_managed_prefix_list.cloudfront[0].id]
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
