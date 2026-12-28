# Backend S3 do ambiente prod — bucket único, state isolado por ambiente.
bucket       = "linx-k3s-tfstate"
key          = "env/prod/terraform.tfstate"
region       = "us-east-2"
use_lockfile = true
