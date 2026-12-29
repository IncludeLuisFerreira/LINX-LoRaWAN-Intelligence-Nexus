# ADR 0008 — K3s de 1 control-plane: SPOF declarado e risco aceite

- **Status:** Aceito (risco explicitamente aceite)
- **Data:** 2026-12-28
- **Issue:** #454

## Contexto

O Terraform provisiona **1 master K3s** (`t3.small`) e workers em subnets
públicas. O control plane (API server, scheduler/controller e datastore
embutido) é um único ponto de falha. Os workers continuam a executar pods já
agendados se o master cair, mas não há agendamento, recuperação automática
nem gestão de estado do cluster. O ALB é opt-in e não cobre todos os
serviços.

## Decisão

- Para o âmbito actual (sandbox/dev e evolução incremental), **aceitar o
  master único como SPOF**, documentado como limitação. **Não anunciar HA
  pleno do cluster nem RTO/RPO de control-plane HA.**
- Mitigações mínimas: backups/export do estado K3s (snapshot SQLite/etcd e
  kubeconfig/segredos fora do nó), runbook de reconstrução via Terraform
  (recriar master e re-registar workers/manifests), monitorização/alarme do
  nó master, workers distribuídos por 3 AZs para sobrevivência de pods e
  `topologySpreadConstraints`/PDB nos workloads críticos.
- Em caso de queda do master, workloads stateless podem continuar em workers
  já agendados, mas novas réplicas/failover de pods ficam bloqueados; RDS/
  RabbitMQ/Redis continuam disponíveis fora do control plane (RDS gerido;
  Rabbit/Redis em workers), sem prometer continuidade do cluster.
- Requisito para remover este risco: 3 control-planes (K3s embedded etcd ou
  RKE2/K3s HA) em 3 AZs com load balancer; fica para issue futura com
  orçamento próprio. Até lá, ADR de HA global deve referir este SPOF.

## Consequências

- SLOs de Postgres/RabbitMQ/Redis são definidos a nível de dados/serviço,
  não de control plane; indisponibilidade do master pode impedir operações
  Kubernetes e recuperação de pods, mesmo com dados disponíveis.
- Runbooks de DR devem incluir reconstrução do cluster e não dependem de HA
  de master.


## Estado de implementação local (ciclo 3)

- Workers passam a ASG multi-AZ (3 AZs) no Terraform; master continua único.
- Runbooks de DR/AZ (`docs/devops/ha-dr-runbook.md`,
  `docs/devops/az-bound-storage-runbook.md`) declaram o SPOF e o procedimento
  de reconstrução. Sem HA de control plane nesta issue.
