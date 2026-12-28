# Runbook — runtime e segurança do docker_provisioner (#440)

## Arquitetura de produção

- O `docker_provisioner` roda no cluster (Deployment `docker-provisioner`) **sem**
  Docker-in-Docker e sem `privileged` no manifest base.
- O daemon Docker fica em **host/VM/nó dedicado**, fora do cluster
  compartilhado. Se for um nó do cluster, aplique taint/labels dedicados
  (`kubectl taint nodes <host> dedicated=linx-docker:NoSchedule`).
- O provisioner conecta via `DOCKER_HOST=tcp://<host-dedicado>:2376` com TLS
  mútuo (`DOCKER_TLS_VERIFY=1`, `DOCKER_CERT_PATH=/certs/docker`). O Secret
  `docker-provisioner-docker-tls` monta `ca.pem`, `cert.pem`, `key.pem` do
  cliente Docker.
- Containers dos tenants e portas `8100-9100` ficam no host dedicado. O bind
  é o IP privado do host dedicado definido em `PROVISION_BIND_HOST` no Secret
  `docker-provisioner-secrets` (nunca `0.0.0.0` em produção). O firewall/
  security group do host deve permitir ingresso em `8100-9100` apenas da origem
  autorizada (gateway/edge/clientes internos) e negar o restante; o
  provisioner não termina TLS nessas portas.
- Isolamento de rede dos containers: cada app nasce em rede bridge `internal`
  (`PROVISION_NETWORK_INTERNAL=true`), sem rota externa/sem egress por padrão.
  Para apps que precisam de broker/DB/registry, o operador cria uma rede bridge
  administrativa allowlisted por firewall do host e define
  `PROVISION_EGRESS_NETWORK=<rede>`; o provisioner conecta o container somente
  a essa rede além da rede interna. Sem essa variável o egress é negado.
- Containers rodam com `PROVISION_USER=1000:1000` (não-root), rootfs
  read-only, `cap_drop=ALL`, `no-new-privileges`, `/tmp` tmpfs com
  `noexec,nosuid,nodev` e limites CPU/RAM/PIDs.
- `DOCKER_HOST` e `PROVISION_BIND_HOST` vêm do Secret
  `docker-provisioner-secrets`; o CIDR do host dedicado no egress da
  NetworkPolicy (base libera somente porta 2376) deve ser restringido por patch
  no ambiente:
  `kubectl -n linx patch networkpolicy docker-provisioner --type=json -p='[{"op":"replace","path":"/spec/egress/1/to/0/ipBlock/cidr","value":"<CIDR_DO_HOST_DEDICADO>/32"}]'`
- `readOnlyRootFilesystem: true` no provisioner; `/tmp` é `emptyDir` em memória.

## Secrets dedicados

O provisioner **não usa** `envFrom: linx-secrets`. Ele consome:

| Secret | Chaves |
| --- | --- |
| `docker-provisioner-secrets` | `APP_SERVICE_TOKEN_PEPPER`, `PROVISIONER_SERVICE_TOKEN`, `DOCKER_HOST`, `PROVISION_BIND_HOST` |
| `linx-grpc-tls` | `ca.crt`, `server.crt`, `server.key`, `client.crt`, `client.key` |
| `docker-provisioner-docker-tls` | `ca.pem`, `cert.pem`, `key.pem` |

```bash
# gRPC mTLS (gera/atualiza linx-grpc-tls com certs de servidor e cliente)
bash scripts/gen-grpc-certs.sh
bash infra/scripts/create-grpc-tls-secret.sh

# Tokens + endpoints dedicados (valores reais do ambiente)
kubectl -n linx create secret generic docker-provisioner-secrets \
  --from-literal=APP_SERVICE_TOKEN_PEPPER="$APP_SERVICE_TOKEN_PEPPER" \
  --from-literal=PROVISIONER_SERVICE_TOKEN="$PROVISIONER_SERVICE_TOKEN" \
  --from-literal=DOCKER_HOST="tcp://<IP_PRIVADO_HOST_DEDICADO>:2376" \
  --from-literal=PROVISION_BIND_HOST="<IP_PRIVADO_HOST_DEDICADO>" \
  --dry-run=client -o yaml | kubectl apply -f -

# Certificados TLS do daemon Docker dedicado (2376)
kubectl -n linx create secret generic docker-provisioner-docker-tls \
  --from-file=ca.pem=ca.pem --from-file=cert.pem=cert.pem \
  --from-file=key.pem=key.pem --dry-run=client -o yaml | kubectl apply -f -
```

## mTLS gRPC

- SANs do certificado do servidor: `docker-provisioner`,
  `docker-provisioner.linx.svc`, `docker-provisioner.linx.svc.cluster.local`,
  `localhost`, `127.0.0.1`.
- O servidor exige certificado de cliente assinado pela CA **e** o metadado
  `authorization: Bearer <PROVISIONER_SERVICE_TOKEN>` (defesa em profundidade).
- Produção falha fechada no startup se faltar qualquer arquivo TLS ou se
  `GRPC_ALLOW_INSECURE=true`. `GRPC_ALLOW_INSECURE` só é aceito em dev/testes,
  e os clientes (`jobs-worker`/`control-api`) também rejeitam
  `PROVISIONER_GRPC_ALLOW_INSECURE=true` quando `ENVIRONMENT=production`.
- Secrets TLS montados com `defaultMode: 0440` e `fsGroup: 1000`.
- Rotação: regenere os certs (ex.: `FORCE=1 bash scripts/gen-grpc-certs.sh`),
  rode `create-grpc-tls-secret.sh`, reinicie `docker-provisioner`, `jobs-worker`
  e `control-api` (`kubectl -n linx rollout restart deployment/...`).
- Rollout em 2 fases:
  1. Suba o provisioner com mTLS na porta segura (`GRPC_PORT=50052`) e, se
     necessário em staging/dev, uma porta legada via `GRPC_INSECURE_PORT` +
     `GRPC_ALLOW_INSECURE=true`. Atualize os clientes (`jobs-worker`,
     `control-api`) com `PROVISIONER_GRPC_CA_CERT_PATH`,
     `PROVISIONER_GRPC_CLIENT_CERT_PATH`, `PROVISIONER_GRPC_CLIENT_KEY_PATH`.
  2. Remova/desligue a porta legada e `GRPC_ALLOW_INSECURE`; valide que os
     clientes só usam TLS.
- Clientes nunca aceitam texto claro por padrão: sem TLS e sem
  `PROVISIONER_GRPC_ALLOW_INSECURE=true`, a chamada falha com 503.
- NetworkPolicy: ingresso apenas de `jobs-worker`/`control-api` em 50052;
  egress apenas DNS (53) e o host Docker dedicado em 2376/TCP.

## Overlay dev/lab: DinD rootless opt-in

`infra/kubernetes/overlays/dev-dind-rootless` é **somente laboratório**.
Adiciona `dind-rootless` com `privileged: true` explícito, `hostNetwork: true`
(para publicar as portas `8100-9100` no nó), storage driver `fuse-overlayfs` e
volumes graváveis `emptyDir`: `/home/rootless/.local/share/docker`, `/run`,
`/tmp`. `readOnlyRootFilesystem: true` continua no container, com esses caminhos
montados. `emptyDir` é efêmero (perde imagens/containers ao recriar o pod);
use PVC se precisar persistir no lab. O overlay limpa os paths
`GRPC_TLS_*`, ativa `GRPC_ALLOW_INSECURE=true` (porta 50052 insegura) e aplica
o mesmo modo dev + `PROVISIONER_GRPC_ALLOW_INSECURE=true` em `jobs-worker` e
`control-api`. Em produção use o host/VM dedicado.

## Egress necessário (host dedicado e pods)

| Origem | Destino permitido | Porta | Finalidade |
| --- | --- | --- | --- |
| Pod provisioner | DNS do cluster | 53 UDP/TCP | Resolver nomes |
| Pod provisioner | Docker daemon dedicado | 2376 TCP | API Docker mTLS |
| Container tenant (host) | DNS interno | 53 | Nome da app/broker/DB |
| Container tenant (host) | Registry de imagens | 443 TCP | Pull de `PROVISION_IMAGE` |
| Container tenant (host) | MQTT/RabbitMQ conforme app | 1883/8883/5672/15672 | Mensageria |
| Container tenant (host) | Postgres/ChirpStack conforme app | 5432/8080/8443 | Dados/telemetria |
| Ingresso do host dedicado | Origem autorizada → 8100-9100 | TCP | API das aplicações tenant |

Qualquer outro destino deve ser negado. Itens `conforme app` são decididos por
aplicação; comece negando tudo e abra só o necessário.

### Smoke de egress (permitido e negado)

```bash
# Permitido: provisioner alcança Docker 2376 (mTLS)
kubectl -n linx exec deploy/docker-provisioner -c provisioner -- \
  python -c "import docker; docker.from_env().ping()"

# Permitido: container tenant alcança o broker/DB configurado (exemplo)
docker run --rm --network linx-app-<APP_ID> busybox nc -zv <host-broker> 5672

# Negado: rede interna do app bloqueia rota externa; para egress allowlisted,
# a negação de destinos fora da lista depende do firewall externo do host.
docker run --rm --network linx-app-<APP_ID> busybox nc -zv -w 3 1.1.1.1 443 \
  && echo FAIL || echo OK_EGRESS_BLOCKED
```

Registre evidência dos comandos (saída e horário) na PR/issue.

## Containers legados

Containers criados antes da #440 não têm `Memory`, `NanoCpus`, `PidsLimit`,
`ReadonlyRootfs`, `CapDrop=ALL` ou `no-new-privileges`. O provisioner **não**
reutiliza nem remove esses containers silenciosamente: a chamada
`ProvisionApplication` retorna `FAILED_PRECONDITION` com instrução de migração.

Migração explícita:

1. Execute `DeprovisionApplication` para o `app_id` (remove container/rede).
2. Execute `ProvisionApplication` novamente; o container é recriado com os
   limites atuais (`PROVISION_MEM_LIMIT`, `PROVISION_CPU_LIMIT`,
   `PROVISION_PIDS_LIMIT`, `read_only`, `cap_drop=ALL`, `no-new-privileges`).

Smoke:

```bash
# Esperado em container legado: FAILED_PRECONDITION e container preservado
grpcurl -cert certs/grpc/client/client.crt -key certs/grpc/client/client.key \
  -cacert certs/grpc/ca/ca.crt -H "authorization: Bearer $PROVISIONER_SERVICE_TOKEN" \
  -d '{"app_id":"<APP_ID>"}' <provisioner>:50052 \
  linx.dockerprovisioner.DockerProvisioner/ProvisionApplication
```

## Validação

```bash
poetry -C linx_core/services/docker_provisioner run pytest
poetry -C linx_core/services/docker_provisioner run pytest tests/test_docker_service.py tests/test_server.py
poetry -C linx_core/shared run pytest tests/test_docker_provisioner_client.py
kubectl kustomize infra/kubernetes
kubectl kustomize infra/kubernetes/overlays/dev-dind-rootless
```
