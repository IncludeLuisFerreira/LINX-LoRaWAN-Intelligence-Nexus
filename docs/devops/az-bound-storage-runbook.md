# Runbook — EBS AZ-bound, falha de worker/AZ e recuperação de PVC

Contexto: AWS EBS CSI + StorageClass `ebs-gp3` (`WaitForFirstConsumer`,
`reclaimPolicy: Retain`, `encrypted: "true"`). Volumes EBS são **AZ-bound**:
o PV tem node affinity da AZ onde foi criado; um pod com PVC não migra
sozinho para outra AZ em caso de falha de nó/AZ (fica `Pending`). Ver ADR 0007.

## 1. Pré-condições

- Driver `ebs.csi.aws.com` instalado e StorageClass `ebs-gp3` presente:
  `kubectl get csidriver ebs.csi.aws.com && kubectl get storageclass ebs-gp3`.
- Nós etiquetados com `topology.kubernetes.io/zone` (pelo cloud provider ou
  label manual no bootstrap dos workers); sem esta label o spread por zona não
  tem efeito.
- PDBs aplicados (`kubectl -n linx get pdb`).

## 2. Deteção e evidência

```bash
scripts/ha-az-failure-test.sh              # evidência read-only (nós/zonas/pods/PVC/PDB)
kubectl -n linx get pods -o wide
kubectl -n linx get pvc -o wide
kubectl -n linx describe pod <pod-pending>
kubectl get events -n linx --sort-by=.lastTimestamp | tail -50
```

Sinais esperados numa falha de 1 AZ:
- Pods stateless (`control-api`, `api-gateway`, `routing`, apps) com réplicas
  noutras AZs continuam `Ready`; PDB impede drain que derrube todas.
- Pods com PVC EBS da AZ falhada ficam `Pending`/`ContainerCreating` com
  evento de volume node affinity/topology (`node(s) had volume node affinity
  conflict` ou `volume ... is not attached`).
- RabbitMQ: 2/3 réplicas saudáveis mantêm quórum 2/3 e filas quorum
  disponíveis (RTO <= 15 min condicionado a confirms/reconnect).
- Redis: Sentinel quorum 2 promove master entre réplicas nas AZs sobreviventes
  (1 master + 1 réplica); AOF everysec limita perda a ~1 s.
- Postgres RDS: endpoint gerido continua disponível (não depende de EBS/nós);
  aplicação reconecta ao standby se o failover RDS ocorrer.

## 3. Recuperação de RabbitMQ (réplica em PVC da AZ falhada)

1. Confirmar quórum 2/3:
   `kubectl -n linx exec rabbitmq-0 -- rabbitmqctl cluster_status` e
   `scripts/ha-rabbitmq-quorum-test.sh`.
2. Quando a AZ/volume não voltar ou o pod não arrancar, **apagar o PVC da
   ordem afectada** (dados são ressincronizados do quórum):
   ```bash
   # Confirmar antes a ordem afectada (ex.: rabbitmq-2) e o PVC correspondente
   kubectl -n linx get pvc data-rabbitmq-2
   kubectl -n linx delete pod rabbitmq-2
   kubectl -n linx delete pvc data-rabbitmq-2
   ```
   O StatefulSet recria o pod; `ebs-gp3` `WaitForFirstConsumer` provisiona um
   volume novo na AZ onde o pod for agendado; o nó entra no cluster e
   ressincroniza filas quorum. Validar `type=quorum`/`replica_count=3`.
3. Até à recuperação existe apenas 2/3 (sem margem para segunda falha);
   evitar drains/upgrades voluntários.
4. Perda total dos 3 volumes: DR por definitions/backup (ver
   `ha-dr-runbook.md` secção 5); mensagens não confirmadas podem perder-se.

## 4. Recuperação de Redis/Sentinel

1. Confirmar master e réplicas:
   `scripts/ha-redis-sentinel-test.sh` e `kubectl -n linx get pods -l app=redis -o wide`.
2. Perda do volume/replica na AZ falhada: tratar como perda dessa réplica,
   **não** tentar mover o mesmo PVC. Remover PVC da réplica afectada para
   reprovisionar na AZ disponível:
   ```bash
   kubectl -n linx delete pod redis-2
   kubectl -n linx delete pvc data-redis-2
   ```
   O script de entrada usa Sentinel para descobrir o master actual e arranca a
   réplica com `REPLICAOF`; ressincroniza a partir do master.
3. Se o master estava na AZ falhada: Sentinel promove uma réplica (quorum 2).
   Validar `SENTINEL get-master-addr-by-name mymaster`, `maxmemory-policy
   noeviction`, `appendonly yes` e escrita.
4. Perda total do DB1: seguir procedimento de emergência do ADR 0006
   (rotacionar JWT/invalidar sessões antes de abrir tráfego).

## 5. Recuperação de worker/AZ AWS

1. Evidência: `scripts/ha-az-failure-test.sh` (dry-run) e, em dev descartável,
   `CONFIRM_AZ_FAILURE=yes WORKER_INSTANCE_ID=i-... scripts/ha-az-failure-test.sh`.
2. O ASG de workers substitui instâncias em falha nas 3 subnets públicas; RDS
   está em subnets privadas com failover gerido (não depende do NAT para o
   data path; NAT único é SPOF apenas de egress das privadas).
3. Confirmar que os PVCs EBS da AZ falhada ficam `Pending` (não migram) e
   executar as secções 3/4 para as réplicas afectadas.
4. Quando a AZ regressar, aguardar substituição/saúde dos volumes e validar
   quórum/Sentinel/PDBs; registar tempo indisponível e ações na issue #454.

## 6. Limitações

- Não há migração automática de volumes EBS entre AZs; a recuperação é
  delete/recreate de PVC + ressincronização.
- `Retain` preserva PVs ao apagar PVC (evita perda acidental); volumes órfãos
  devem ser limpos manualmente após validação para evitar custo.
- NAT único e master K3s único são SPOFs declarados (ADRs 0005/0008).
