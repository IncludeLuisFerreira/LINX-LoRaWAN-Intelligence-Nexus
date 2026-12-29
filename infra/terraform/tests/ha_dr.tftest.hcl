mock_provider "aws" {
  mock_resource "aws_sns_topic" {
    defaults = {
      arn = "arn:aws:sns:us-east-2:123456789012:linx-dev-alerts"
    }
  }

  mock_resource "aws_iam_policy" {
    defaults = {
      arn = "arn:aws:iam::123456789012:policy/linx-ebs-csi"
    }
  }

  mock_resource "aws_launch_template" {
    defaults = {
      id = "lt-0123456789abcdef0"
    }
  }

  mock_data "aws_availability_zones" {
    defaults = {
      names = ["us-east-2a", "us-east-2b", "us-east-2c"]
    }
  }

  mock_data "aws_kms_alias" {
    defaults = {
      target_key_arn = "arn:aws:kms:us-east-2:123456789012:key/00000000-0000-0000-0000-000000000000"
    }
  }
}

variables {
  key_name     = "test-key"
  ssh_cidr     = "203.0.113.10/32"
  rds_password = "test-rds-password-1234"
}

run "ha_dr_network_rds_asg" {
  command = apply

  assert {
    condition     = length(aws_subnet.private) == 3
    error_message = "devem existir 3 subnets privadas para RDS multi-AZ"
  }

  assert {
    condition     = aws_subnet.public_c.availability_zone == "us-east-2c"
    error_message = "a subnet pública C deve ficar na terceira AZ"
  }

  assert {
    condition     = aws_nat_gateway.nat.subnet_id == aws_subnet.public.id
    error_message = "NAT Gateway deve ficar na subnet pública A"
  }

  assert {
    condition     = length(aws_route_table_association.private) == 3
    error_message = "as 3 subnets privadas devem ser associadas à route table privada"
  }

  assert {
    condition     = aws_db_instance.postgres.multi_az == true
    error_message = "RDS deve ser Multi-AZ"
  }

  assert {
    condition     = aws_db_instance.postgres.publicly_accessible == false
    error_message = "RDS não pode ser publicamente acessível"
  }

  assert {
    condition     = aws_db_instance.postgres.backup_retention_period >= 7
    error_message = "RDS deve ter backup_retention_period >= 7 para PITR"
  }

  assert {
    condition     = aws_db_instance.postgres.deletion_protection == true
    error_message = "RDS deve ter deletion_protection habilitado"
  }

  assert {
    condition     = aws_db_instance.postgres.skip_final_snapshot == false
    error_message = "RDS deve criar snapshot final (skip_final_snapshot=false)"
  }

  assert {
    condition     = aws_db_instance.postgres.storage_encrypted == true
    error_message = "RDS deve ter storage cifrado"
  }

  assert {
    condition     = aws_db_instance.postgres.db_subnet_group_name == aws_db_subnet_group.rds.name
    error_message = "RDS deve usar o DB subnet group privado"
  }

  assert {
    condition     = length(aws_db_subnet_group.rds.subnet_ids) == 3
    error_message = "DB subnet group deve incluir as 3 subnets privadas"
  }

  assert {
    condition     = aws_security_group.rds.name == "linx-rds"
    error_message = "security group do RDS deve ser linx-rds"
  }

  assert {
    condition     = aws_autoscaling_group.worker.desired_capacity == 3
    error_message = "ASG de workers deve ter desired_capacity=3 por omissão"
  }

  assert {
    condition     = length(aws_autoscaling_group.worker.vpc_zone_identifier) == 3
    error_message = "ASG de workers deve abranger as 3 subnets públicas"
  }

  assert {
    condition     = aws_iam_policy.ebs_csi.name == "linx-ebs-csi"
    error_message = "policy IAM do EBS CSI deve chamar-se linx-ebs-csi"
  }

  assert {
    condition     = aws_iam_role_policy_attachment.k3s_ebs_csi.role == aws_iam_role.k3s_node.name
    error_message = "policy ebs-csi deve estar associada ao role dos nós K3s"
  }
}
