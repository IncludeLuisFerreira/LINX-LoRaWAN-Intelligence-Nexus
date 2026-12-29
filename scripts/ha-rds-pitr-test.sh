#!/usr/bin/env bash
# Teste de restore PITR do RDS (DR: RTO <= 4h, RPO <= 5 min) — #454.
#
# Por omissão faz dry-run. Para executar:
#   CONFIRM_PITR_RESTORE=yes AWS_REGION=us-east-2 DB_ID=linx-dev-postgres \
#     PITR_SOURCE_URL='postgresql://...@<source-endpoint>:5432/linx' \
#     PITR_VALIDATE_URL='postgresql://...@<restored-endpoint>:5432/linx' \
#     scripts/ha-rds-pitr-test.sh
#
# O script escreve um marcador com timestamp de commit no banco de origem,
# espera que o LatestRestorableTime cubra esse ponto (<=5 min = RPO alvo),
# restaura para ~1s depois do commit preservando classe/subnet group/SG/
# Multi-AZ da origem, e valida que o marcador existe (e que um marcador
# posterior ao target NÃO foi restaurado), além de tabelas/alembic_version.
set -euo pipefail

AWS_REGION="${AWS_REGION:-us-east-2}"
DB_ID="${DB_ID:-linx-dev-postgres}"
MAX_RTO_SECONDS="${MAX_RTO_SECONDS:-14400}"
MAX_RPO_SECONDS="${MAX_RPO_SECONDS:-300}"
MAX_RESTORE_WAIT_SECONDS="${MAX_RESTORE_WAIT_SECONDS:-600}"
RESTORED_ID="${RESTORED_ID:-${DB_ID}-pitr-$(date -u +%Y%m%d%H%M%S)}"
PROBE_TABLE="${PROBE_TABLE:-ha_dr_pitr_probe}"
MARKER="pitr-$(date -u +%Y%m%dT%H%M%SZ)-$$"
AFTER_MARKER="${MARKER}-after"

die() { echo "ERROR: $*" >&2; exit 1; }
case "$PROBE_TABLE" in
  *[!A-Za-z0-9_]*|'') die "PROBE_TABLE inválido: $PROBE_TABLE" ;;
esac

if [ "${CONFIRM_PITR_RESTORE:-}" != "yes" ]; then
  cat <<MSG
DRY-RUN: nenhum restore PITR foi executado.
Plano:
  1. Ler LatestRestorableTime/DBInstanceClass/DBSubnetGroup/SGs/MultiAZ de $DB_ID.
  2. Inserir marcador "$MARKER" com timestamp de commit em PITR_SOURCE_URL e
     aguardar LatestRestorableTime cobrir o ponto (RPO alvo <= ${MAX_RPO_SECONDS}s).
  3. aws rds restore-db-instance-to-point-in-time --source-db-instance-identifier $DB_ID \\
       --target-db-instance-identifier $RESTORED_ID --restore-time <UTC> \\
       --db-instance-class <origem> --db-subnet-group-name <origem> \\
       --vpc-security-group-ids <origem> --multi-az/--no-multi-az \\
       --deletion-protection --region $AWS_REGION
  4. Aguardar available e medir RTO (alvo <= ${MAX_RTO_SECONDS}s).
  5. Validar marcador/commit timestamp, ausência do marcador posterior ao
     target, tabelas e alembic_version em PITR_VALIDATE_URL.
Para executar: CONFIRM_PITR_RESTORE=yes PITR_SOURCE_URL=... PITR_VALIDATE_URL=... $0
MSG
  exit 0
fi

command -v aws >/dev/null 2>&1 || die "aws CLI não encontrado"
command -v psql >/dev/null 2>&1 || die "psql não encontrado"
command -v python3 >/dev/null 2>&1 || die "python3 não encontrado"
: "${PITR_SOURCE_URL:?PITR_SOURCE_URL é obrigatório com CONFIRM_PITR_RESTORE=yes}"
: "${PITR_VALIDATE_URL:?PITR_VALIDATE_URL é obrigatório com CONFIRM_PITR_RESTORE=yes}"

psql_q() {
  local url="$1"; shift
  psql "$url" -v ON_ERROR_STOP=1 -q -tAc "$1"
}

epoch_of() {
  python3 - "$1" <<'PY'
import datetime, sys
raw = sys.argv[1].strip().replace("Z", "+00:00")
try:
    dt = datetime.datetime.fromisoformat(raw)
except ValueError:
    dt = datetime.datetime.strptime(raw, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=datetime.timezone.utc)
if dt.tzinfo is None:
    dt = dt.replace(tzinfo=datetime.timezone.utc)
print(int(dt.timestamp()))
PY
}

latest="$(aws rds describe-db-instances --db-instance-identifier "$DB_ID" \
  --region "$AWS_REGION" --query 'DBInstances[0].LatestRestorableTime' --output text)"
[ -n "$latest" ] && [ "$latest" != "None" ] || die "LatestRestorableTime indisponível (PITR desligado?)"

source_class="$(aws rds describe-db-instances --db-instance-identifier "$DB_ID" \
  --region "$AWS_REGION" --query 'DBInstances[0].DBInstanceClass' --output text)"
source_subnet_group="$(aws rds describe-db-instances --db-instance-identifier "$DB_ID" \
  --region "$AWS_REGION" --query 'DBInstances[0].DBSubnetGroup.DBSubnetGroupName' --output text)"
source_sgs="$(aws rds describe-db-instances --db-instance-identifier "$DB_ID" \
  --region "$AWS_REGION" --query 'DBInstances[0].VpcSecurityGroups[].VpcSecurityGroupId' --output text \
  | tr -s '[:space:]' ',' | sed 's/^,//;s/,$//')"
source_multiaz="$(aws rds describe-db-instances --db-instance-identifier "$DB_ID" \
  --region "$AWS_REGION" --query 'DBInstances[0].MultiAZ' --output text)"

[ -n "$source_class" ] && [ "$source_class" != "None" ] || die "DBInstanceClass da origem indisponível"
[ -n "$source_subnet_group" ] && [ "$source_subnet_group" != "None" ] || die "DBSubnetGroup da origem indisponível"
[ -n "$source_sgs" ] && [ "$source_sgs" != "None" ] || die "VpcSecurityGroups da origem indisponível"

DB_INSTANCE_CLASS="${PITR_DB_INSTANCE_CLASS:-$source_class}"
DB_SUBNET_GROUP="${PITR_DB_SUBNET_GROUP:-$source_subnet_group}"
VPC_SECURITY_GROUPS="${PITR_VPC_SECURITY_GROUP_IDS:-$source_sgs}"
MULTI_AZ="${PITR_MULTI_AZ:-$source_multiaz}"
case "$MULTI_AZ" in
  true|True|TRUE) MULTI_AZ=true ;;
  false|False|FALSE) MULTI_AZ=false ;;
  *) die "MultiAZ inválido: $MULTI_AZ" ;;
esac

# Escreve marcador com timestamp de commit na origem.
psql_q "$PITR_SOURCE_URL" \
  "CREATE TABLE IF NOT EXISTS ${PROBE_TABLE} (marker text primary key, committed_at timestamptz NOT NULL);"
commit_ts="$(psql_q "$PITR_SOURCE_URL" \
  "INSERT INTO ${PROBE_TABLE}(marker, committed_at) VALUES ('${MARKER}', clock_timestamp())
   RETURNING to_char(committed_at AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS.US\"Z\"');")"
[ -n "$commit_ts" ] || die "não foi possível obter commit timestamp do marcador"
commit_epoch="$(epoch_of "$commit_ts")"

if [ -n "${PITR_TARGET_TIME:-}" ]; then
  target="$PITR_TARGET_TIME"
  target_epoch="$(epoch_of "$target")"
  [ "$target_epoch" -ge "$commit_epoch" ] || die "PITR_TARGET_TIME ($target) é anterior ao commit do marcador ($commit_ts)"
  [ $(( target_epoch - commit_epoch )) -le "$MAX_RPO_SECONDS" ] \
    || die "PITR_TARGET_TIME dista >${MAX_RPO_SECONDS}s do commit do marcador (RPO alvo)"
else
  # Ponto alvo: 1s depois do commit do marcador; aguardar LatestRestorableTime
  # cobri-lo dentro da janela de RPO (<=5 min).
  target_epoch=$(( commit_epoch + 1 ))
  target="$(python3 - "$target_epoch" <<'PY'
import datetime, sys
dt = datetime.datetime.fromtimestamp(int(sys.argv[1]), datetime.timezone.utc)
print(dt.strftime("%Y-%m-%dT%H:%M:%SZ"))
PY
)"
  rpo_start=$(date +%s)
  reached=0
  while [ $(( $(date +%s) - rpo_start )) -le "$MAX_RESTORE_WAIT_SECONDS" ]; do
    latest_now="$(aws rds describe-db-instances --db-instance-identifier "$DB_ID" \
      --region "$AWS_REGION" --query 'DBInstances[0].LatestRestorableTime' --output text)"
    if [ -n "$latest_now" ] && [ "$latest_now" != "None" ]; then
      latest_epoch="$(epoch_of "$latest_now")"
      if [ "$latest_epoch" -ge "$target_epoch" ]; then
        reached=1
        break
      fi
    fi
    sleep 10
  done
  rpo_elapsed=$(( $(date +%s) - rpo_start ))
  [ "$reached" = "1" ] || die "LatestRestorableTime não cobriu o marcador; RPO > ${MAX_RESTORE_WAIT_SECONDS}s"
  [ "$rpo_elapsed" -le "$MAX_RPO_SECONDS" ] || die "RPO ${rpo_elapsed}s excedeu alvo ${MAX_RPO_SECONDS}s"
fi

# Marcador posterior ao target não deve aparecer no restore.
psql_q "$PITR_SOURCE_URL" \
  "INSERT INTO ${PROBE_TABLE}(marker, committed_at) VALUES ('${AFTER_MARKER}', clock_timestamp());"

echo "[pitr] source=$DB_ID target=$RESTORED_ID restore_time=$target class=$DB_INSTANCE_CLASS subnet=$DB_SUBNET_GROUP sgs=$VPC_SECURITY_GROUPS multiaz=$MULTI_AZ"
start=$(date +%s)
restore_args=(
  --source-db-instance-identifier "$DB_ID"
  --target-db-instance-identifier "$RESTORED_ID"
  --restore-time "$target"
  --db-instance-class "$DB_INSTANCE_CLASS"
  --db-subnet-group-name "$DB_SUBNET_GROUP"
  --vpc-security-group-ids "$VPC_SECURITY_GROUPS"
  --deletion-protection
  --region "$AWS_REGION"
  --query 'DBInstance.{Id:DBInstanceIdentifier,Status:DBInstanceStatus,Class:DBInstanceClass,SubnetGroup:DBSubnetGroup.DBSubnetGroupName,MultiAZ:MultiAZ}'
  --output json
)
if [ "$MULTI_AZ" = "true" ]; then
  restore_args+=(--multi-az)
else
  restore_args+=(--no-multi-az)
fi
aws rds restore-db-instance-to-point-in-time "${restore_args[@]}"

aws rds wait db-instance-available \
  --db-instance-identifier "$RESTORED_ID" \
  --region "$AWS_REGION"

elapsed=$(( $(date +%s) - start ))
endpoint="$(aws rds describe-db-instances --db-instance-identifier "$RESTORED_ID" \
  --region "$AWS_REGION" --query 'DBInstances[0].Endpoint.Address' --output text)"
echo "[pitr] restore available em ${elapsed}s (alvo <= ${MAX_RTO_SECONDS}s) endpoint=$endpoint"
[ "$elapsed" -le "$MAX_RTO_SECONDS" ] || die "RTO de restore ${elapsed}s excedeu ${MAX_RTO_SECONDS}s"

tables="$(psql_q "$PITR_VALIDATE_URL" "SELECT count(*) FROM information_schema.tables WHERE table_schema='public'")"
alembic="$(psql_q "$PITR_VALIDATE_URL" "SELECT version_num FROM alembic_version LIMIT 1" 2>/dev/null || echo unknown)"
[ "${tables:-0}" -gt 0 ] || die "restore sem tabelas"

marker_present="$(psql_q "$PITR_VALIDATE_URL" \
  "SELECT count(*) FROM ${PROBE_TABLE} WHERE marker='${MARKER}'" 2>/dev/null || echo 0)"
marker_after="$(psql_q "$PITR_VALIDATE_URL" \
  "SELECT count(*) FROM ${PROBE_TABLE} WHERE marker='${AFTER_MARKER}'" 2>/dev/null || echo 0)"
restored_commit="$(psql_q "$PITR_VALIDATE_URL" \
  "SELECT to_char(committed_at AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS.US\"Z\"') FROM ${PROBE_TABLE} WHERE marker='${MARKER}'" 2>/dev/null || true)"

[ "$marker_present" = "1" ] || die "marcador PITR ($MARKER) ausente no restore"
[ "$marker_after" = "0" ] || die "restore incluiu marcador posterior ao restore-time ($AFTER_MARKER)"
[ -n "$restored_commit" ] || die "commit timestamp do marcador ausente no restore"
restored_epoch="$(epoch_of "$restored_commit")"
[ "$restored_epoch" -le "$target_epoch" ] || die "marcador restaurado tem commit posterior ao restore-time"
rpo_actual=$(( target_epoch - restored_epoch ))
[ "$rpo_actual" -le "$MAX_RPO_SECONDS" ] || die "RPO medido ${rpo_actual}s excedeu ${MAX_RPO_SECONDS}s"
echo "[pitr] validação OK: tables=$tables alembic=$alembic marker=$MARKER commit=$restored_commit rpo=${rpo_actual}s target=$target"

if [ "${DELETE_RESTORED:-}" = "yes" ]; then
  aws rds modify-db-instance --db-instance-identifier "$RESTORED_ID" \
    --no-deletion-protection --apply-immediately --region "$AWS_REGION" >/dev/null
  aws rds delete-db-instance --db-instance-identifier "$RESTORED_ID" \
    --skip-final-snapshot --region "$AWS_REGION" >/dev/null
  echo "[pitr] instância restaurada $RESTORED_ID removida"
fi
