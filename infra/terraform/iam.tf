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
        # Somente leitura de métricas para a visão operacional do control_api
        # (#455). Sem DescribeAlarms/ListMetrics: o dashboard/alarmes ficam no
        # Terraform e o cliente só consulta GetMetricData filtrado por tenant.
        Sid      = "CloudWatchReadMetrics"
        Effect   = "Allow"
        Action   = "cloudwatch:GetMetricData"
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
        ]
        Resource = "${aws_s3_bucket.backups.arn}/postgres/*"
      },
      {
        Sid    = "PostgresRestoreS3"
        Effect = "Allow"
        Action = [
          "s3:GetObject",
        ]
        Resource = "${aws_s3_bucket.backups.arn}/postgres/*"
      },
      {
        Sid      = "PostgresRestoreListS3"
        Effect   = "Allow"
        Action   = "s3:ListBucket"
        Resource = aws_s3_bucket.backups.arn
      },
    ]
  })
}

###############################################################################
# IAM — AWS EBS CSI driver (ADR 0007, #454)
#
# Fase inicial: policy associada ao role dos nós (credenciais via IMDSv2).
# Isto alarga o privilégio do role; evolução futura: IRSA/OIDC dedicado.
###############################################################################

resource "aws_iam_policy" "ebs_csi" {
  name        = "linx-ebs-csi"
  description = "Permissões do AWS EBS CSI driver para volumes/snapshots gp3 dos workloads LINX"

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "EbsCsiVolumes"
        Effect = "Allow"
        Action = [
          "ec2:CreateVolume",
          "ec2:DeleteVolume",
          "ec2:AttachVolume",
          "ec2:DetachVolume",
          "ec2:ModifyVolume",
          "ec2:DescribeVolumes",
          "ec2:DescribeVolumesModifications",
          "ec2:DescribeVolumeStatus",
          "ec2:DescribeAvailabilityZones",
          "ec2:DescribeInstances",
          "ec2:DescribeTags",
          "ec2:CreateTags",
          "ec2:DeleteTags",
          "ec2:EnableFastSnapshotRestores",
          "ec2:DisableFastSnapshotRestores",
        ]
        Resource = "*"
      },
      {
        Sid    = "EbsCsiSnapshots"
        Effect = "Allow"
        Action = [
          "ec2:CreateSnapshot",
          "ec2:DeleteSnapshot",
          "ec2:DescribeSnapshots",
          "ec2:ListSnapshotsInRecycleBin",
        ]
        Resource = "*"
      },
      {
        Sid    = "EbsCsiKms"
        Effect = "Allow"
        Action = [
          "kms:CreateGrant",
          "kms:ListGrants",
          "kms:RevokeGrant",
          "kms:Decrypt",
          "kms:DescribeKey",
          "kms:GetKeyPolicy",
          "kms:GenerateDataKeyWithoutPlaintext",
          "kms:ReEncryptFrom",
          "kms:ReEncryptTo",
        ]
        Resource = data.aws_kms_alias.ebs.target_key_arn
      },
    ]
  })

  tags = {
    Name = "linx-ebs-csi"
  }
}

resource "aws_iam_role_policy_attachment" "k3s_ebs_csi" {
  role       = aws_iam_role.k3s_node.name
  policy_arn = aws_iam_policy.ebs_csi.arn
}

resource "aws_iam_instance_profile" "k3s_node" {
  name = "linx-k3s-node"
  role = aws_iam_role.k3s_node.name

  tags = {
    Name = "linx-k3s-node"
  }
}
