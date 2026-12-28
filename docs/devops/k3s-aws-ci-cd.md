# CI/CD do cluster K3s na AWS (issue #278)

O provisionamento do cluster K3s da sandbox era feito pelo Terraform em
`infra/terraform`, com state remoto no backend S3 (`linx-k3s-tfstate`) e lock
nativo do bucket (`use_lockfile`, sem DynamoDB); o bucket é criado uma única vez
pelo bootstrap manual.

> **Estado atual:** o antigo `.github/workflows/terraform.yml` (apply/destroy)
> foi removido na [issue #287](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/287).
> O `.github/workflows/terraform-ci.yml` roda apenas `fmt -check`,
> `validate -backend=false` e `test` com `mock_provider` em PR/push (sem
> credenciais AWS). O `plan` via Actions é somente `workflow_dispatch` em
> `main`, protegido por GitHub Environment (`terraform-plan-<env>`) e OIDC
> (`vars.AWS_TERRAFORM_PLAN_ROLE_ARN`), nunca em PR/fork; o `apply`/`destroy`
> continuam locais, com credenciais próprias. O state é por ambiente em
> `environments/{dev,prod}.backend.hcl` (bucket único `linx-k3s-tfstate`, keys
> `env/dev/terraform.tfstate` e `env/prod/terraform.tfstate`). O deploy dos
> manifests é manual: como a porta 6443 do K3s é restrita à VPC, o `kubectl`
> roda no master via SSH, com o namespace `linx`, o Secret `linx-secrets` e
> `kubectl apply -k infra/kubernetes` (ou `infra/kubernetes/overlays/prod/<deploy>`
> em prod).

Desde a Entrega 4 (#339), o Terraform também provisiona IAM de menor privilégio
(`linx-k3s-node`), token/segredos no SSM, CloudWatch Logs/alarmes/SNS e um ALB
opt-in; o Fluent Bit (base) e o mTLS gRPC (overlay opt-in) continuam sendo
aplicados pelos manifests. O status real, o roteiro de demonstração e as
limitações estão em
[Entrega 4 — Tolerância a Falhas e Segurança](../entrega-4.md).

O passo a passo completo — bootstrap, apply/destroy, deploy e diagnóstico — está no runbook
[`infra/terraform/README.md`](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/blob/develop/infra/terraform/README.md); o contexto e os
critérios de aceite estão na
[issue #278](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/278).
