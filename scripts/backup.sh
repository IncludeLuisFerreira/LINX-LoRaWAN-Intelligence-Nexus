#!/usr/bin/env bash
# Backup diário do PostgreSQL do plano de controle para S3 (issue #107).
#
# Entradas (ambiente):
#   DATABASE_URL       obrigatória; aceita postgresql+psycopg://, postgres://
#                      ou postgresql://
#   BACKUP_S3_BUCKET   obrigatória; bucket destino
#   BACKUP_S3_PREFIX   opcional; prefixo das chaves (default: postgres)
#   AWS_REGION         opcional; default us-east-2
#
# Saída: s3://<bucket>/<prefix>/linx-<UTC>.dump (custom format, restaurável
# com pg_restore). A retenção é feita pelo lifecycle do bucket no Terraform.

set -euo pipefail

log() { printf '[backup] %s\n' "$*"; }
die() { printf '[backup] ERROR: %s\n' "$*" >&2; exit 1; }

: "${DATABASE_URL:?DATABASE_URL is required}"
: "${BACKUP_S3_BUCKET:?BACKUP_S3_BUCKET is required}"

BACKUP_S3_PREFIX="${BACKUP_S3_PREFIX:-postgres}"
AWS_REGION="${AWS_REGION:-us-east-2}"

normalize_db_url() {
  local url="$1"
  url="${url//postgresql+psycopg:\/\//postgresql:\/\/}"
  url="${url//postgres:\/\//postgresql:\/\/}"
  printf '%s' "$url"
}

command -v pg_dump >/dev/null 2>&1 || die "pg_dump not found"
command -v pg_restore >/dev/null 2>&1 || die "pg_restore not found"
command -v aws >/dev/null 2>&1 || die "aws CLI not found"

DB_URL="$(normalize_db_url "$DATABASE_URL")"
TIMESTAMP="$(date -u +%Y%m%dT%H%M%SZ)"
OBJECT_NAME="linx-${TIMESTAMP}.dump"

WORKDIR="$(mktemp -d)"
trap 'rm -rf "$WORKDIR"' EXIT
DUMP_PATH="${WORKDIR}/${OBJECT_NAME}"

log "dumping database to ${OBJECT_NAME}"
pg_dump --format=custom --no-owner --no-privileges --file "$DUMP_PATH" "$DB_URL"

[ -s "$DUMP_PATH" ] || die "pg_dump produced an empty file"

log "validating dump with pg_restore --list"
pg_restore --list "$DUMP_PATH" >/dev/null || die "dump is not readable by pg_restore"

S3_URI="s3://${BACKUP_S3_BUCKET}/${BACKUP_S3_PREFIX}/${OBJECT_NAME}"
log "uploading to ${S3_URI}"
aws s3 cp "$DUMP_PATH" "$S3_URI" \
  --sse AES256 \
  --only-show-errors \
  --region "$AWS_REGION"

log "backup complete: ${S3_URI}"
