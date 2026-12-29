#!/usr/bin/env bash
# Evidência/teste de Redis Sentinel 3+3 com AOF/auth/TLS (ADR 0006, #454).
# Alvo HA: RTO <= 5 min, RPO <= 1 s. Por omissão só evidência;
# destrutivo com CONFIRM_SENTINEL_FAILOVER=yes.
set -euo pipefail

NAMESPACE="${NAMESPACE:-linx}"
MAX_RTO_SECONDS="${MAX_RTO_SECONDS:-300}"
MAX_WAIT_SECONDS="${MAX_WAIT_SECONDS:-300}"

die() { echo "ERROR: $*" >&2; exit 1; }
command -v kubectl >/dev/null 2>&1 || die "kubectl não encontrado"

for app in redis redis-sentinel; do
  count="$(kubectl -n "$NAMESPACE" get pods -l "app=$app" --field-selector=status.phase=Running \
    -o jsonpath='{range .items[*]}{.metadata.name}{"\n"}{end}' | wc -l | tr -d ' ')"
  echo "$app running=$count"
  [ "$count" -eq 3 ] || die "esperadas 3 réplicas $app running (got $count)"
done

sentinel_pod="$(kubectl -n "$NAMESPACE" get pods -l app=redis-sentinel \
  -o jsonpath='{range .items[*]}{.metadata.name}{"\n"}{end}' | awk 'NR==1{print; exit}')"
[ -n "$sentinel_pod" ] || die "nenhum pod Sentinel encontrado"

sentinel_cli() {
  kubectl -n "$NAMESPACE" exec "$sentinel_pod" -- sh -c \
    'REDISCLI_AUTH="$REDIS_SENTINEL_PASSWORD" redis-cli --tls --cacert /etc/redis/tls/ca.crt -h 127.0.0.1 -p 26379 --no-auth-warning "$@"' sh "$@"
}
redis_cli_db() {
  local pod="$1" db="$2"; shift 2
  kubectl -n "$NAMESPACE" exec "$pod" -- sh -c \
    'DB="$1"; shift; REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli --tls --cacert /etc/redis/tls/ca.crt -h 127.0.0.1 -p 6379 --no-auth-warning -n "$DB" "$@"' sh "$db" "$@"
}
redis_cli() {
  local pod="$1"; shift
  redis_cli_db "$pod" 0 "$@"
}

# Sentinel pode devolver hostname (announce-hostnames) ou IP; resolver para pod.
resolve_redis_pod() {
  local addr="$1"
  kubectl -n "$NAMESPACE" get pods -l app=redis \
    -o jsonpath='{range .items[*]}{.metadata.name}{"\t"}{.status.podIP}{"\n"}{end}' |
    while IFS=$'\t' read -r name ip; do
      fqdn="${name}.redis-headless.${NAMESPACE}.svc.cluster.local"
      short="${name}.redis-headless"
      if [ "$addr" = "$name" ] || [ "$addr" = "$ip" ] || [ "$addr" = "$fqdn" ] || [ "$addr" = "$short" ]; then
        printf '%s\n' "$name"
        break
      fi
    done
}

sentinel_master_host() {
  sentinel_cli SENTINEL get-master-addr-by-name mymaster | awk 'NR==1{print; exit}'
}

echo "== Sentinel master =="
master_addr="$(sentinel_cli SENTINEL get-master-addr-by-name mymaster)"
echo "$master_addr"
master_host="$(printf '%s\n' "$master_addr" | awk 'NR==1{print; exit}')"
[ -n "$master_host" ] || die "Sentinel não devolveu master"
master_pod="$(resolve_redis_pod "$master_host")"
if [ -n "${REDIS_MASTER_POD:-}" ]; then
  master_pod="$REDIS_MASTER_POD"
fi
[ -n "$master_pod" ] || die "não foi possível resolver master '$master_host' para pod (use REDIS_MASTER_POD)"
echo "master pod=$master_pod host=$master_host"

role="$(redis_cli "$master_pod" INFO replication | awk -F: '/^role:/{gsub(/\r/,"",$2); print $2}')"
[ "$role" = "master" ] || die "pod $master_pod não é master (role=$role) segundo Sentinel"

echo "== config no master ($master_pod) =="
redis_cli "$master_pod" CONFIG GET appendonly
appendonly="$(redis_cli "$master_pod" CONFIG GET appendonly | awk 'END{print}')"
[ "$appendonly" = "yes" ] || die "appendonly não é yes no master ($appendonly)"
redis_cli "$master_pod" CONFIG GET maxmemory-policy
noeviction="$(redis_cli "$master_pod" CONFIG GET maxmemory-policy | awk 'END{print}')"
[ "$noeviction" = "noeviction" ] || die "maxmemory-policy não é noeviction ($noeviction)"

echo "== auth/TLS negativos (devem falhar) =="
if kubectl -n "$NAMESPACE" exec "$master_pod" -- redis-cli -h 127.0.0.1 -p 6379 ping >/dev/null 2>&1; then
  die "porta plaintext sem TLS aceitou ligação"
fi
if kubectl -n "$NAMESPACE" exec "$master_pod" -- sh -c \
  'redis-cli --tls --cacert /etc/redis/tls/ca.crt -h 127.0.0.1 -p 6379 ping' 2>/dev/null | grep -q PONG; then
  die "Redis aceitou ligação TLS sem password"
fi
echo "OK: plaintext recusado e auth obrigatória"

if [ "${CONFIRM_SENTINEL_FAILOVER:-}" != "yes" ]; then
  echo "DRY-RUN: para falhar o master e medir failover use CONFIRM_SENTINEL_FAILOVER=yes $0"
  exit 0
fi

pre_key="ha:sentinel:pre:$(date +%s):$$"
redis_cli_db "$master_pod" 1 SET "$pre_key" ok >/dev/null
redis_cli_db "$master_pod" 2 SET "$pre_key" ok >/dev/null
replica_pod=""
for p in $(kubectl -n "$NAMESPACE" get pods -l app=redis \
  -o jsonpath='{range .items[*]}{.metadata.name}{"\n"}{end}'); do
  if [ "$p" != "$master_pod" ]; then
    replica_pod="$p"
    break
  fi
done
[ -n "$replica_pod" ] || die "nenhuma réplica encontrada para validar replicação DB1/DB2"
replicated=0
deadline=$(( $(date +%s) + 20 ))
while [ "$(date +%s)" -le "$deadline" ]; do
  v1="$(redis_cli_db "$replica_pod" 1 GET "$pre_key" 2>/dev/null || true)"
  v2="$(redis_cli_db "$replica_pod" 2 GET "$pre_key" 2>/dev/null || true)"
  if [ "$v1" = "ok" ] && [ "$v2" = "ok" ]; then
    replicated=1
    break
  fi
  sleep 1
done
[ "$replicated" = "1" ] || die "réplica $replica_pod não recebeu chaves DB1/DB2 antes do failover"

victim="${REDIS_MASTER_POD:-$master_pod}"
[ "$victim" = "$master_pod" ] || die "REDIS_MASTER_POD=$victim difere do master descoberto via Sentinel ($master_pod)"
echo "[sentinel] a eliminar master pod=$victim host=$master_host em $(date -u +%FT%TZ)"
start=$(date +%s)
kubectl -n "$NAMESPACE" delete pod "$victim" --wait=false

ok=0
new_host=""
new_pod=""
while [ $(( $(date +%s) - start )) -le "$MAX_WAIT_SECONDS" ]; do
  new_host="$(sentinel_master_host 2>/dev/null || true)"
  if [ -n "$new_host" ]; then
    candidate="$(resolve_redis_pod "$new_host" || true)"
    if [ -n "$candidate" ] && [ "$candidate" != "$victim" ]; then
      candidate_role="$(redis_cli "$candidate" INFO replication 2>/dev/null | awk -F: '/^role:/{gsub(/\r/,"",$2); print $2}' || true)"
      if [ "$candidate_role" = "master" ]; then
        new_pod="$candidate"
        post_key="ha:failover:$(date +%s):$$"
        if redis_cli_db "$new_pod" 1 SET "$post_key" ok >/dev/null 2>&1 \
          && [ "$(redis_cli_db "$new_pod" 1 GET "$post_key" 2>/dev/null || true)" = "ok" ] \
          && redis_cli_db "$new_pod" 2 SET "$post_key" ok >/dev/null 2>&1 \
          && [ "$(redis_cli_db "$new_pod" 2 GET "$post_key" 2>/dev/null || true)" = "ok" ] \
          && [ "$(redis_cli_db "$new_pod" 1 GET "$pre_key" 2>/dev/null || true)" = "ok" ] \
          && [ "$(redis_cli_db "$new_pod" 2 GET "$pre_key" 2>/dev/null || true)" = "ok" ]; then
          new_aof="$(redis_cli_db "$new_pod" 0 CONFIG GET appendonly 2>/dev/null | awk 'END{print}')"
          new_policy="$(redis_cli_db "$new_pod" 0 CONFIG GET maxmemory-policy 2>/dev/null | awk 'END{print}')"
          if [ "$new_aof" = "yes" ] && [ "$new_policy" = "noeviction" ]; then
            ok=1
            break
          fi
        fi
      fi
    fi
  fi
  sleep 3
done
elapsed=$(( $(date +%s) - start ))
echo "[sentinel] tempo=${elapsed}s (alvo <= ${MAX_RTO_SECONDS}s)"
[ "$ok" = "1" ] || die "Sentinel não promoveu réplica/write DB1+DB2 em ${MAX_WAIT_SECONDS}s"
[ "$elapsed" -le "$MAX_RTO_SECONDS" ] || die "RTO ${elapsed}s excedeu ${MAX_RTO_SECONDS}s"
echo "[sentinel] OK: novo master pod=$new_pod host=$new_host; AOF=yes/noeviction e escrita/leitura DB1+DB2 confirmadas"
