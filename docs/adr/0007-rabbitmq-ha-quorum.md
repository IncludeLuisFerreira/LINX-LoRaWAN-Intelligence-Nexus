# ADR 0007 — RabbitMQ quorum em 3 AZs, EBS CSI e migração de filas clássicas

- **Status:** Aceito para implementação local — evidência de failover/migração em ambiente dev pendente (sem apply nesta issue)
- **Data:** 2026-12-28
- **Issue:** #454

## Contexto

O RabbitMQ actual é 1 Deployment efémero (`replicas: 1`, sem volume), usado
por `jobs_worker`, `telemetry_edge`/`routing` e bootstrap de utilizadores
(`rabbitmq-routing-bootstrap`). O K3s usa `local-path` por omissão e o role
`linx-k3s-node` não tem permissões EBS CSI. Não há HA de broker nem
persistência.

## Decisão

1. **EBS CSI:** instalar o driver AWS EBS CSI no k3s (Helm chart fixado via
   Terraform/provider Helm ou kustomize no overlay de plataforma), criar
   `StorageClass` `ebs-gp3` com
   `provisioner: ebs.csi.aws.com`,
   `volumeBindingMode: WaitForFirstConsumer`, `allowVolumeTopology: true`,
   `encrypted: true` e `reclaimPolicy: Retain`. Criar IAM policy
   `linx-ebs-csi` (CreateVolume/AttachVolume/DetachVolume/DeleteVolume,
   DescribeVolumes/Snapshots, CreateSnapshot/DeleteSnapshot/ModifyVolume,
   KMS para a chave EBS) e associá-la ao role dos nós `linx-k3s-node` numa
   primeira fase (o controller obtém credenciais por IMDSv2); documentar
   alargamento de privilégio do role e evolução futura para IRSA/OIDC. O
   controller deve usar ServiceAccount sem token de API desnecessário e
   leader election.
2. **RabbitMQ HA:** StatefulSet de 3 réplicas em 3 AZs com
   `topologySpreadConstraints` (ou anti-afinidade obrigatória por AZ),
   peer discovery Kubernetes, Service headless + Service de cliente,
   `rabbitmq_peer_discovery_k8s`, utilizadores/vhosts/permissões geridos
   idempotentemente pelo bootstrap/definitions. Quorum queues por omissão
   para filas duráveis críticas (3 réplicas, `x-queue-type=quorum`),
   publisher confirms e consumers com retry/backoff. `rabbitmq-routing-bootstrap`
   continua one-shot/Job idempotente, reexecutado após recuperação do cluster;
   não é workload replicado.
3. **Volumes AZ-bound:** cada PVC EBS fica numa AZ; um pod com PVC não migra
   sozinho para outra AZ (o PV tem node affinity de topologia). Em falha de
   1 AZ:
   - as 2 réplicas sobreviventes mantêm quórum 2/3 e as filas quorum ficam
     disponíveis; **RPO=0** para mensagens publicadas com confirms e
     replicadas no quórum, **RTO<=15 min** para publish/consume após
     detecção/reeleição e reconexão dos clientes, **condicionado** a que as
     2 réplicas restantes estejam saudáveis e os clientes reconectem;
   - a réplica perdida não volta sozinha porque o PVC está na AZ falhada.
     Runbook: após AZ regressar, recuperar nó/volume ou, para rejoin limpo,
     apagar o PVC da ordem afectada e deixar o StorageClass criar volume
     noutra AZ; a réplica sincroniza do quórum. Até lá não há tolerância a
     uma segunda falha (estado degradado 2/3).
   - perda total do cluster (3 AZs/volumes): mensagens não confirmadas podem
     perder-se; backup diário de definitions (utilizadores/vhosts/filas) e
     restauração em cluster novo; RPO de mensagens não é garantido em DR
     total — documentar explicitamente ou adicionar snapshot/backup se o
     negócio exigir. SLO de DR de mensagens separado do failover.
4. **Migração de filas clássicas para quorum (sem alterar nome em runtime):**
   - inventariar `rabbitmqctl list_queues name type durable auto_delete
     arguments consumers messages` e exportar definitions antes;
   - parar/drenar produtores ou usar janela de manutenção; filas quorum não
     são convertidas in-place em todos os casos. Plano: drenar mensagens das
     clássicas, exportar definitions, apagar/redeclarar as filas duráveis
     com `x-queue-type=quorum` em 3 nós, validar `type=quorum` e
     `replica_count=3`, retomar produtores; filas efémeras/exclusivas
     permanecem clássicas se necessário;
   - rollback: manter definitions clássicas exportadas e o Deployment antigo
     como caminho de reversão durante a janela; se a validação falhar,
     restaurar definitions/versão anterior e voltar ao broker único antes de
     aceitar tráfego, documentando perda de mensagens apenas do período de
     teste. Testar migração e rollback primeiro em dev.
5. **Clientes:** manter URL lógica do Service, mas garantir reconnect com
   backoff e múltiplos endpoints/`RABBITMQ_AMQP_URLS` se o cliente suportar;
   testar falha de nó e reconexão. Routing/consumers passam a ter 2 réplicas
   com PDB/anti-afinidade.

## Consequências

- 3 pods + 3 volumes EBS + controller CSI aumentam custo e complexidade;
  `ebs-gp3` substitui `local-path` para estado persistente.
- Quorum queues exigem publishers com confirms para RPO=0; sem confirms o
  SLO não se aplica. Filas clássicas transitórias não ganham HA.
- O storage AZ-bound obriga a runbook de recriação de PVC; não prometer
  migração automática de pod entre AZs.


## Estado de implementação local (ciclo 3 — sem apply)

- `infra/kubernetes/base/rabbitmq.yaml`: StatefulSet 3 réplicas em 3 AZs com
  peer discovery Kubernetes (RBAC mínimo), EBS `ebs-gp3` por réplica, config
  `default_queue_type=quorum`, PDB `minAvailable=2`, topology spread e
  readiness com `check_if_node_is_quorum_critical`.
- `rabbitmq-routing-bootstrap` mantém-se Job one-shot idempotente.
- `infra/kubernetes/base/storageclass-ebs-gp3.yaml` + policy IAM
  `linx-ebs-csi` associada ao role dos nós (alargamento documentado; IRSA
  futuro).
- `scripts/ha-rabbitmq-quorum-test.sh` para evidência/failover; migração de
  filas clássicas para quorum continua a exigir janela/drenagem e rollback
  documentados na secção 4.
- **Pendente:** instalar EBS CSI em cluster dev, exportar definitions, testar
  failover 2/3, recuperação de PVC/AZ e migração/rollback. A aplicação deve
  garantir publisher confirms/reconnect.
