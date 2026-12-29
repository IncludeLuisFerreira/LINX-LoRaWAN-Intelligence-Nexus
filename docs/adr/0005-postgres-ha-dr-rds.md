# ADR 0005 — PostgreSQL de controlo em RDS Multi-AZ (com fallback CNPG/Patroni)

- **Status:** **Proposto/BLOQUEADO** — condicionado à validação de
  orçamento/spend limit, SCP/RCP e disponibilidade do RDS em `us-east-2`.
  Decisão de arquitetura tomada e Terraform/manifests preparados localmente,
  mas **não aceite/aplicado** até anexar a evidência da secção "Gate de
  validação" à issue #454. Nenhum `terraform apply` de RDS/NAT/VPC/ASG foi
  executado.
- **Data:** 2026-12-28
- **Issue:** #454 (épico #436)

## Contexto

O PostgreSQL do plano de controlo é um StatefulSet de 2 pods
(`bitnamilegacy/postgresql:15`) com `postgres-0` primary fixo, sem failover
automático, em single-AZ. O backup existente (#107) é um `pg_dump` diário
para S3, sem PITR nem continuidade de WAL. O objectivo de HA/DR não pode
anunciar "RTO <= 1 h" para restore enquanto o restore documentado é um dump
diário de até 24 h.

O diagrama actual do Terraform tem apenas 2 subnets públicas (sem NAT/private
subnets); não existe subnet group privado nem security group de RDS.

## Decisão proposta

1. **HA de disponibilidade:** RDS for PostgreSQL **Multi-AZ DB instance** em
   `us-east-2`, com standby síncrono noutra AZ, failover automático, backup
   automatizado com PITR e storage cifrado (KMS). O controlo de aplicação
   liga-se ao endpoint RDS; `postgres-0`/`postgres-1` saem do caminho.
2. **Rede:** VPC existente expandida para **3 AZs** (`us-east-2a/b/c`):
   - 3 subnets públicas (ALB/nós k3s; a AZ-C é adicionada);
   - 3 subnets privadas dedicadas a RDS com route table própria;
   - **1 NAT Gateway** em `us-east-2a` para egress das subnets privadas
     (opção mínima de custo; ver custos abaixo);
   - DB subnet group com as 3 subnets privadas; RDS
     `publicly_accessible = false`; security group `linx-rds` só aceita
     TCP/5432 do security group dos nós k3s (`linx-k3s-node`) e de jobs de
     migração/restore autorizados. Sem `0.0.0.0/0`.
3. **Retenção/PITR:** `backup_retention_period >= 7` dias (WAL/transaction
   logs incluídos), `deletion_protection = true`, `skip_final_snapshot =
   false`, cópia final retida; validar que `timescaledb` não é exigido pelo
   schema do controlo (o schema actual é PostgreSQL 15 standard) e que a
   versão major escolhida é compatível com as migrations Alembic.
4. **SLOs separados (sem contradição):**
   - **Failover RDS (HA):** RTO **<= 5 min**, RPO **0** (standby síncrono)
     medido do instante do failover forçado até escrita/leitura da aplicação
     voltar a ter sucesso.
   - **DR/PITR restore:** RTO **<= 4 h**, RPO **<= 5 min** (PITR até ao
     último transaction log) medido do início do restore até aplicação
     validada num banco restaurado. O dump diário S3 (#107) mantém-se como
     camada secundária, com RPO até 24 h e RTO <= 4 h, explicitamente
     distinto do failover.
5. **Gate de validação em `us-east-2` (antes de aceitar este ADR/aplicar):**
   - Plano/plano de gastos: confirmar spend limit e orçamento disponível em
     AWS Settings > Billing; anexar estimativa de custo mensal (RDS
     Multi-AZ + storage + backup + NAT Gateway, além dos nós existentes) e
     aprovação explícita do incremento.
   - SCP/RCP: listar políticas aplicáveis ao projecto e confirmar que não
     bloqueiam `rds:CreateDBInstance`, `rds:CreateDBSubnetGroup`,
     `ec2:CreateNatGateway`, `ec2:AllocateAddress`, `kms:*` necessário,
     `rds:CreateDBInstanceReadReplica`/snapshots. Anexar output redigido.
   - Disponibilidade: `aws rds describe-orderable-db-instance-options
     --region us-east-2 --engine postgres --db-instance-class db.t4g.micro`
     (e classe alternativa `db.t3.micro`) e quotas RDS; confirmar AZs
     disponíveis (`ec2 describe-availability-zones`). Anexar versão/engine
     que suporta Multi-AZ e PITR.
   - **Estado nesta revisão:** a sessão AWS/MCP expirou e não foi possível
     executar a validação. O ADR fica **Proposto/BLOQUEADO**; repetir os
     comandos com `aws login --region us-east-2 --profile linx-dev` e anexar
     evidência à issue #454. Se RDS/KMS/NAT ou orçamento forem negados,
     activar o fallback.
6. **Fallback explícito:** **CloudNativePG (CNPG)** ou **Patroni** em k3s,
   com 3 réplicas em 3 AZs, cada uma com PVC EBS CSI `ebs-gp3` na sua AZ,
   replicação síncrona, failover/eleição automática, backup WAL/PITR para S3
   e `pgBackRest`/objeto equivalente. O failover usa a réplica com volume na
   AZ sobrevivente; o volume perdido não migra de AZ (recriar PVC/réplica).
   Fallback tem mais custo operacional e não é gerido; só é escolhido se o
   gate RDS falhar.

## Consequências

- Aplicação passa a depender de endpoint DNS gerido e de reconexão
  (`pool_pre_ping`/retry) durante failover; medir e documentar.
- O Terraform ganha subnets privadas, route tables, NAT Gateway, DB subnet
  group, RDS, security group e KMS (se CMK); mudanças de subnet podem
  substituir instâncias existentes — planear janela e backup.
- Custo adicional a validar antes do apply: RDS Multi-AZ (instância + storage
  + backups) e NAT Gateway (~US$ 33/mês fixo + tráfego em `us-east-2`, preços
  a confirmar na altura); 1 NAT é SPOF de egress das subnets privadas, mas o
  failover RDS não depende do NAT para o data path. Alternativa futura: 3 NAT
  Gateways (multi-AZ) se o orçamento permitir.
- O dump lógico diário continua a existir para restore secundário; PITR é a
  via primária de DR.


## Estado de implementação local (ciclo 3 — sem apply)

- `infra/terraform/rds.tf`: RDS Multi-AZ, subnet group privado (3 subnets/3 AZs),
  `publicly_accessible=false`, SG `linx-rds` (TCP/5432 só do SG dos nós),
  `backup_retention_period>=7`, `deletion_protection=true`,
  `skip_final_snapshot=false`, storage cifrado.
- `infra/terraform/network.tf`: 3 subnets públicas, 3 privadas, 1 NAT Gateway
  (SPOF de egress declarado); `compute.tf`: ASG multi-AZ de workers.
- Scripts de evidência/testes: `scripts/ha-rds-evidence.sh`,
  `scripts/ha-rds-failover-test.sh`, `scripts/ha-rds-pitr-test.sh`.
- `infra/kubernetes/base/postgres.yaml` removido; backup lógico S3 mantém-se
  como camada secundária.
- **Pendente (bloqueante):** evidência AWS do gate (orçamento/SCP/RCP/
  disponibilidade/quota) e testes reais de failover/PITR/S3 restore. Só depois
  o ADR pode passar a Aceito e o apply ser autorizado.
