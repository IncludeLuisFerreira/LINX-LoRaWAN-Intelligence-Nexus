# Compute — instâncias EC2 master e workers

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
