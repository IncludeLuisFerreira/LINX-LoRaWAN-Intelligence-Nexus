# IAM — role e instance profile dos nós K3s

###############################################################################
# IAM — role/instance profile de menor privilégio para os nós
###############################################################################

resource "aws_iam_role" "k3s_node" {
  name        = "linx-k3s-node"
  description = "Role dos nos K3s: logs/metricas CloudWatch, leitura do token/segredos no SSM e decrypt via alias/aws/ssm."

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Action = "sts:AssumeRole"
        Principal = {
          Service = "ec2.amazonaws.com"
        }
      }
    ]
  })

  tags = {
    Name = "linx-k3s-node"
  }
}

resource "aws_iam_role_policy" "k3s_node" {
  name = "linx-k3s-node"
  role = aws_iam_role.k3s_node.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "K3sContainerLogs"
        Effect = "Allow"
        Action = [
          "logs:CreateLogStream",
          "logs:PutLogEvents",
          "logs:DescribeLogStreams",
        ]
        Resource = [
          aws_cloudwatch_log_group.k3s.arn,
          "${aws_cloudwatch_log_group.k3s.arn}:*",
        ]
      },
      {
        Sid      = "DescribeLogGroups"
        Effect   = "Allow"
        Action   = "logs:DescribeLogGroups"
        Resource = "*"
      },
      {
        Sid      = "CloudWatchMetrics"
        Effect   = "Allow"
        Action   = "cloudwatch:PutMetricData"
        Resource = "*"
      },
      {
        Sid    = "ReadLinxParameters"
        Effect = "Allow"
        Action = [
          "ssm:GetParameter",
          "ssm:GetParameters",
        ]
        Resource = local.ssm_parameter_arns
      },
      {
        Sid      = "DecryptSsmSecureStrings"
        Effect   = "Allow"
        Action   = "kms:Decrypt"
        Resource = data.aws_kms_alias.ssm.target_key_arn
      },
      {
        Sid    = "PostgresBackupS3"
        Effect = "Allow"
        Action = [
          "s3:PutObject",
          "s3:AbortMultipartUpload",
          "s3:GetObject",
        ]
        Resource = "${aws_s3_bucket.backups.arn}/*"
      },
      {
        Sid      = "PostgresBackupList"
        Effect   = "Allow"
        Action   = "s3:ListBucket"
        Resource = aws_s3_bucket.backups.arn
      },
    ]
  })
}

resource "aws_iam_instance_profile" "k3s_node" {
  name = "linx-k3s-node"
  role = aws_iam_role.k3s_node.name

  tags = {
    Name = "linx-k3s-node"
  }
}
