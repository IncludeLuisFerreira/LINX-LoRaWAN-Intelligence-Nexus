#!/usr/bin/env bash
# Teste de failover RDS Multi-AZ (HA: RTO <= 300s, RPO=0) — #454.
#
# Por omissão faz dry-run. Para executar:
#   CONFIRM_FAILOVER=yes DATABASE_URL='postgresql://user:pass@<endpoint>:5432/postgres' \
#     AWS_REGION=us-east-2 DB_ID=linx-dev-postgres scripts/ha-rds-failover-test.sh
#
# Mede o tempo desde o reboot forçado até escrita+leitura voltarem a ter
# sucesso depois de uma disrupção real (estado RDS não-available ou falha de
# ligação), e confirma que o marcador commitado antes do failover persiste.
set -euo pipefail

AWS_REGION="${AWS_REGION:-us-east-2}"
DB_ID="${DB_ID:-linx-dev-postgres}"
MAX_RTO_SECONDS="${MAX_RTO_SECONDS:-300}"
MAX_WAIT_SECONDS="${MAX_WAIT_SECONDS:-600}"
PROBE_TABLE="${PROBE_TABLE:-ha_dr_probe}"
MARKER="failover-$(date -u +%Y%m%dT%H%M%SZ)-$$"
RECOVERY_MARKER="${MARKER}-recovery"

die() { echo "ERROR: $*" >&2; exit 1; }
case "$PROBE_TABLE" in
  *[!A-Za-z0-9_]*|'') die "PROBE_TABLE inválido: $PROBE_TABLE" ;;
esac

if [ "${CONFIRM_FAILOVER:-}" != "yes" ]; then
  cat <<MSG
DRY-RUN: nenhum failover foi executado.
Plano:
  1. Criar tabela "$PROBE_TABLE" e inserir marcador "$MARKER" (RPO=0).
  2. aws rds reboot-db-instance --db-instance-identifier $DB_ID --force-failover --region $AWS_REGION
  3. Aguardar disrupção real (estado RDS != available ou falha de ligação)
     e depois escrita+leitura de "$RECOVERY_MARKER" + marcador original.
  4. Medir RTO até escrita/leitura confirmadas (alvo <= ${MAX_RTO_SECONDS}s).
Para executar: CONFIRM_FAILOVER=yes DATABASE_URL=... $0
MSG
  exit 0
fi

command -v aws >/dev/null 2>&1 || die "aws CLI não encontrado"
command -v psql >/dev/null 2>&1 || die "psql não encontrado"
: "${DATABASE_URL:?DATABASE_URL é obrigatório com CONFIRM_FAILOVER=yes}"

psql_db() {
  psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -q -tAc "$1"
}

db_state() {
  aws rds describe-db-instances \
    --db-instance-identifier "$DB_ID" \
    --region "$AWS_REGION" \
    --query 'DBInstances[0].{Status:DBInstanceStatus,MultiAZ:MultiAZ}' \
    --output json 2>/dev/null || true
}

created="$(psql_db "CREATE TABLE IF NOT EXISTS ${PROBE_TABLE} (marker text primary key, created_at timestamptz NOT NULL DEFAULT clock_timestamp()); SELECT 'ok';")"
[ "$created" = "ok" ] || die "não foi possível preparar a tabela de probe"
psql_db "INSERT INTO ${PROBE_TABLE}(marker) VALUES ('${MARKER}');" >/dev/null
[ "$(psql_db "SELECT count(*) FROM ${PROBE_TABLE} WHERE marker='${MARKER}';")" = "1" ] \
  || die "marcador não commitado antes do failover"

echo "[failover] iniciando reboot --force-failover de $DB_ID em $(date -u +%FT%TZ)"
start=$(date +%s)
reboot_state="$(aws rds reboot-db-instance \
  --db-instance-identifier "$DB_ID" \
  --force-failover \
  --region "$AWS_REGION" \
  --query 'DBInstance.{Status:DBInstanceStatus,MultiAZ:MultiAZ}' \
  --output json)"
echo "$reboot_state"
saw_disruption=0
case "$reboot_state" in
  *'"Status": "available"'*|*'"Status":"available"'*) ;;
  *) saw_disruption=1 ;;
esac

ok=0
while [ $(( $(date +%s) - start )) -le "$MAX_WAIT_SECONDS" ]; do
  state="$(db_state)"
  # Só conta disrupção com JSON válido e status RDS != available; erro
  # transitório da API (status vazio) não é prova de failover.
  status="$(printf '%s' "$state" | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d["Status"])' 2>/dev/null || true)"
  if [ -n "$status" ] && [ "$status" != "available" ]; then
    saw_disruption=1
  fi

  # Qualquer falha de ligação/consulta durante o reboot conta como disrupção.
  if ! psql_db "SELECT 1;" >/dev/null 2>&1; then
    saw_disruption=1
  elif [ "$saw_disruption" = "1" ] && [ "$status" = "available" ]; then
    # Valida escrita e leitura no novo primário, preservando o marcador pré-failover.
    if psql_db "INSERT INTO ${PROBE_TABLE}(marker) VALUES ('${RECOVERY_MARKER}')
                 ON CONFLICT (marker) DO UPDATE SET created_at = clock_timestamp();" >/dev/null 2>&1; then
      orig="$(psql_db "SELECT count(*) FROM ${PROBE_TABLE} WHERE marker='${MARKER}';" 2>/dev/null || echo 0)"
      rec="$(psql_db "SELECT count(*) FROM ${PROBE_TABLE} WHERE marker='${RECOVERY_MARKER}';" 2>/dev/null || echo 0)"
      if [ "$orig" = "1" ] && [ "$rec" = "1" ]; then
        ok=1
        break
      fi
    fi
  fi
  sleep 2
done
elapsed=$(( $(date +%s) - start ))
echo "[failover] disrupcao_observada=${saw_disruption} tempo=${elapsed}s (alvo <= ${MAX_RTO_SECONDS}s)"
[ "$saw_disruption" = "1" ] || die "não foi observada disrupção/failover real em ${MAX_WAIT_SECONDS}s"
[ "$ok" = "1" ] || die "aplicação não recuperou escrita/leitura em ${MAX_WAIT_SECONDS}s"
[ "$elapsed" -le "$MAX_RTO_SECONDS" ] || die "RTO ${elapsed}s excedeu alvo ${MAX_RTO_SECONDS}s"
psql_db "SELECT marker, created_at FROM ${PROBE_TABLE} WHERE marker IN ('${MARKER}','${RECOVERY_MARKER}') ORDER BY marker;"
echo "[failover] OK: RPO=0 confirmado (marcador pré-failover) e escrita+leitura pós-failover; RTO=${elapsed}s"
