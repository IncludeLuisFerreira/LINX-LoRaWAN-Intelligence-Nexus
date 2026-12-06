# Entry point — provider e backend do Terraform

###############################################################################
# Terraform — Cluster K3s leve na AWS (project: Lynx)
# Região padrão: us-east-2 | Backend remoto S3 com lock nativo (use_lockfile)
#
# Recursos: VPC com 2 subnets públicas, master + workers K3s, IAM de menor
# privilégio, token no SSM, CloudWatch (logs/alarmes/SNS) e ALB opt-in.
###############################################################################

terraform {
  # use_lockfile existe a partir do Terraform 1.10.
  required_version = ">= 1.10.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.0"
    }
  }

  backend "s3" {
    bucket       = "linx-k3s-tfstate" # nome globalmente único (ver README)
    key          = "terraform.tfstate"
    region       = "us-east-2"
    use_lockfile = true # lock nativo no S3 (sem DynamoDB)
  }
}

provider "aws" {
  region  = var.aws_region
  profile = var.aws_profile

  default_tags {
    tags = {
      Project     = "linx"
      Environment = var.environment
      ManagedBy   = "terraform"
    }
  }
}
