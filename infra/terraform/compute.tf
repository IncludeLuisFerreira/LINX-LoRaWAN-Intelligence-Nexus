# Compute — master K3s único e workers em ASG multi-AZ (#454)

###############################################################################
# EC2 — Master (K3s server, SPOF declarado no ADR 0008)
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
    aws_iam_role_policy_attachment.k3s_ebs_csi,
    aws_ssm_parameter.k3s_token,
  ]

  tags = {
    Name = "k3s-master"
    Role = "server"
  }
}

###############################################################################
# EC2 — Workers K3s em Auto Scaling Group distribuído por 3 AZs
###############################################################################

resource "aws_launch_template" "worker" {
  name_prefix            = "k3s-worker-"
  image_id               = data.aws_ami.ubuntu.id
  instance_type          = "t3.small"
  key_name               = var.key_name
  vpc_security_group_ids = [aws_security_group.k3s.id]
  user_data = base64encode(templatefile("${path.module}/templates/k3s-worker.sh.tftpl", {
    k3s_token_parameter = aws_ssm_parameter.k3s_token.name
    aws_region          = var.aws_region
    master_private_ip   = aws_instance.master.private_ip
  }))

  iam_instance_profile {
    name = aws_iam_instance_profile.k3s_node.name
  }

  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required"
    http_put_response_hop_limit = 2
  }

  block_device_mappings {
    device_name = "/dev/sda1"
    ebs {
      volume_type = "gp3"
      volume_size = 20
      encrypted   = true # usa a chave AWS-managed alias/aws/ebs
    }
  }

  tag_specifications {
    resource_type = "instance"

    tags = {
      Name = "k3s-worker"
      Role = "agent"
    }
  }

  tags = {
    Name = "k3s-worker-lt"
  }
}

resource "aws_autoscaling_group" "worker" {
  name                = "${local.name_prefix}-k3s-workers"
  vpc_zone_identifier = [aws_subnet.public.id, aws_subnet.public_b.id, aws_subnet.public_c.id]
  min_size            = var.node_count
  desired_capacity    = var.node_count
  max_size            = var.max_worker_count

  # Registro automático dos workers no target group quando o ALB está ativo.
  target_group_arns = var.enable_alb ? [aws_lb_target_group.identity_api[0].arn] : []

  launch_template {
    id      = aws_launch_template.worker.id
    version = "$Latest"
  }

  instance_refresh {
    strategy = "Rolling"
    preferences {
      min_healthy_percentage = 50
      instance_warmup        = 120
    }
  }

  tag {
    key                 = "Name"
    value               = "k3s-worker"
    propagate_at_launch = true
  }

  tag {
    key                 = "Role"
    value               = "agent"
    propagate_at_launch = true
  }

  depends_on = [
    aws_iam_role_policy.k3s_node,
    aws_iam_role_policy_attachment.k3s_ebs_csi,
    aws_instance.master,
  ]
}
