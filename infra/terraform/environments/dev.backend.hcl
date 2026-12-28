# Backend S3 do ambiente dev — bucket único, state isolado por ambiente.
bucket       = "linx-k3s-tfstate"
key          = "env/dev/terraform.tfstate"
region       = "us-east-2"
use_lockfile = true
