#!/usr/bin/env bash
# Evidência read-only do RDS Multi-AZ/PITR (ADR 0005, #454).
# Uso: AWS_PROFILE=linx-dev AWS_REGION=us-east-2 DB_ID=linx-dev-postgres \
#        scripts/ha-rds-evidence.sh
# Não altera recursos AWS. Anexar a saída redigida à issue #454.
set -euo pipefail

AWS_REGION="${AWS_REGION:-us-east-2}"
DB_ID="${DB_ID:-linx-dev-postgres}"
EVIDENCE_FILE="${EVIDENCE_FILE:-}"

die() { echo "ERROR: $*" >&2; exit 1; }
command -v aws >/dev/null 2>&1 || die "aws CLI não encontrado"
command -v jq >/dev/null 2>&1 || die "jq não encontrado"

RAW="$(aws rds describe-db-instances \
  --db-instance-identifier "$DB_ID" \
  --region "$AWS_REGION" \
  --query 'DBInstances[0].{Identifier:DBInstanceIdentifier,Engine:Engine,EngineVersion:EngineVersion,Class:DBInstanceClass,Status:DBInstanceStatus,MultiAZ:MultiAZ,PubliclyAccessible:PubliclyAccessible,BackupRetentionPeriod:BackupRetentionPeriod,StorageEncrypted:StorageEncrypted,DeletionProtection:DeletionProtection,Endpoint:Endpoint,DBSecurityGroups:DBSecurityGroups,DBSubnetGroup:DBSubnetGroup,LatestRestorableTime:LatestRestorableTime,AllocatedStorage:AllocatedStorage,StorageType:StorageType}' \
  --output json)"

printf '%s\n' "$RAW" | jq .

fail=0
check() {
  local name="$1" cond="$2"
  if [ "$cond" = "true" ]; then
    echo "OK: $name"
  else
    echo "FAIL: $name" >&2
    fail=1
  fi
}

check "MultiAZ=true" "$(jq -r '.MultiAZ == true' <<<"$RAW")"
check "PubliclyAccessible=false" "$(jq -r '.PubliclyAccessible == false' <<<"$RAW")"
check "BackupRetentionPeriod>=7" "$(jq -r '.BackupRetentionPeriod >= 7' <<<"$RAW")"
check "StorageEncrypted=true" "$(jq -r '.StorageEncrypted == true' <<<"$RAW")"
check "DeletionProtection=true" "$(jq -r '.DeletionProtection == true' <<<"$RAW")"
check "DBSubnetGroup com 3 subnets" "$(jq -r '(.DBSubnetGroup.Subnets | length) == 3' <<<"$RAW")"

if [ -n "$EVIDENCE_FILE" ]; then
  {
    echo "# RDS evidence $(date -u +%FT%TZ) db=$DB_ID region=$AWS_REGION"
    printf '%s\n' "$RAW" | jq .
  } > "$EVIDENCE_FILE"
  echo "Evidência guardada em $EVIDENCE_FILE"
fi

[ "$fail" = "0" ] || die "RDS não cumpre os requisitos HA/DR"
echo "RDS HA/DR OK (read-only)."
