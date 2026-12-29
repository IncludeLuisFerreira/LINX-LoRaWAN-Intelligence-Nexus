# PostgreSQL gerido em RDS Multi-AZ (ADR 0005, #454)
#
# BLOQUEIO DE APPLY: este recurso só pode ser aplicado depois de cumprido o
# gate de evidência do ADR 0005 (orçamento/spend limit, SCP/RCP,
# disponibilidade de classe/engine e quotas em us-east-2). Até lá o ADR fica
# Proposto/BLOQUEADO e o apply de Terraform está proibido nesta issue.

resource "aws_db_subnet_group" "rds" {
  name        = "${local.name_prefix}-rds"
  description = "Subnets privadas em 3 AZs para o PostgreSQL gerido"
  subnet_ids  = aws_subnet.private[*].id

  tags = {
    Name = "${local.name_prefix}-rds-subnets"
  }
}

resource "aws_security_group" "rds" {
  name        = "linx-rds"
  description = "RDS PostgreSQL: TCP/5432 apenas do SG dos nos K3s"
  vpc_id      = aws_vpc.k3s.id

  ingress {
    description     = "PostgreSQL from K3s nodes"
    from_port       = 5432
    to_port         = 5432
    protocol        = "tcp"
    security_groups = [aws_security_group.k3s.id]
  }

  egress {
    description = "RDS responses"
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }

  tags = {
    Name = "linx-rds"
  }
}

resource "aws_db_instance" "postgres" {
  identifier     = "${local.name_prefix}-postgres"
  engine         = "postgres"
  engine_version = var.rds_engine_version
  instance_class = var.rds_instance_class

  allocated_storage     = var.rds_allocated_storage
  max_allocated_storage = var.rds_max_allocated_storage
  storage_type          = "gp3"
  storage_encrypted     = true # chave AWS-managed alias/aws/rds

  db_name  = var.rds_db_name
  username = var.rds_username
  password = var.rds_password
  port     = 5432

  multi_az               = true
  publicly_accessible    = false
  db_subnet_group_name   = aws_db_subnet_group.rds.name
  vpc_security_group_ids = [aws_security_group.rds.id]

  backup_retention_period    = var.rds_backup_retention_period
  backup_window              = "03:00-04:00"
  maintenance_window         = "sun:04:30-sun:05:30"
  copy_tags_to_snapshot      = true
  auto_minor_version_upgrade = true
  deletion_protection        = true
  skip_final_snapshot        = false
  final_snapshot_identifier  = "${local.name_prefix}-postgres-final"

  tags = {
    Name = "${local.name_prefix}-postgres"
  }

  lifecycle {
    precondition {
      condition     = length(trimspace(var.rds_password)) >= 12
      error_message = "Gate ADR 0005: apply do RDS bloqueado enquanto rds_password estiver vazio/curto (defina TF_VAR_rds_password ou tfvars local)."
    }
  }
}
