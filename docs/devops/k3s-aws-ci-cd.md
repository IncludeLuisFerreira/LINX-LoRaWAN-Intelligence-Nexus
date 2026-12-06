# CI/CD do cluster K3s na AWS (issue #278)

O provisionamento do cluster K3s da sandbox era feito pelo Terraform em
`infra/terraform`, com state remoto no backend S3 (`linx-k3s-tfstate`) e lock
nativo do bucket (`use_lockfile`, sem DynamoDB); o bucket é criado uma única vez
pelo bootstrap manual.

> **Estado atual:** o workflow de CI `.github/workflows/terraform.yml` foi
> removido na [issue #287](https://github.com/IncludeLuisFerreira/LINX-LoRaWAN-Intelligence-Nexus/issues/287).
> Não há mais `apply`/`destroy` automatizado nem deploy de manifests pelo
> GitHub Actions. O `apply` e o `destroy` devem ser executados localmente, com
> credenciais próprias, e o deploy dos manifests passa a ser manual: como a
> porta 6443 do K3s é restrita à VPC, o `kubectl` roda no master via SSH, com o
> namespace `linx`, o Secret `linx-secrets` e `kubectl apply -k infra/kubernetes`.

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
