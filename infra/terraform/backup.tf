# Backup do PostgreSQL (issue #107): bucket S3 dos dumps diários gerados pelo
# CronJob postgres-backup. Retenção de 7 dias via lifecycle; o nome aleatório
# evita colisão global e é exposto em `backup_bucket_name`.

resource "random_id" "backup_suffix" {
  byte_length = 3
}

resource "aws_s3_bucket" "backups" {
  bucket        = "linx-backups-${random_id.backup_suffix.hex}"
  force_destroy = false

  tags = {
    Name = "linx-backups"
  }
}

resource "aws_s3_bucket_versioning" "backups" {
  bucket = aws_s3_bucket.backups.id

  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "backups" {
  bucket = aws_s3_bucket.backups.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_public_access_block" "backups" {
  bucket = aws_s3_bucket.backups.id

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_lifecycle_configuration" "backups" {
  bucket = aws_s3_bucket.backups.id

  # NoncurrentVersionExpiration exige versioning habilitado no primeiro apply;
  # o provider cria os dois recursos em paralelo sem esta dependência.
  depends_on = [aws_s3_bucket_versioning.backups]

  rule {
    id     = "expire-postgres-dumps"
    status = "Enabled"

    filter {
      prefix = "postgres/"
    }

    expiration {
      days = 7
    }

    noncurrent_version_expiration {
      noncurrent_days = 1
    }

    abort_incomplete_multipart_upload {
      days_after_initiation = 1
    }
  }
}
