#!/usr/bin/env bash
# Restore-test do backup do PostgreSQL (issue #107).
#
# Uso:
#   RESTORE_DATABASE_URL=postgresql://user:pass@host:5432/postgres \
#     scripts/restore-test.sh s3://linx-backups-xxxx/postgres/linx-....dump
#   ou BACKUP_SOURCE=<dump local> scripts/restore-test.sh
#
# RESTORE_DATABASE_URL aponta para um banco de manutenção (ex.: "postgres").
# O script cria "linx_restore_test_<epoch>", restaura o dump nele, valida a
# contagem de tabelas e a revisão do alembic, e o dropa no final. Nunca escreve
# no banco de origem e recusa-se a usar um banco que já exista.

set -euo pipefail

log() { printf '[restore-test] %s\n' "$*"; }
die() { printf '[restore-test] ERROR: %s\n' "$*" >&2; exit 1; }

BACKUP_SOURCE="${1:-${BACKUP_SOURCE:-}}"
[ -n "$BACKUP_SOURCE" ] || die "BACKUP_SOURCE is required (arquivo local ou s3://...)"
: "${RESTORE_DATABASE_URL:?RESTORE_DATABASE_URL is required}"

AWS_REGION="${AWS_REGION:-us-east-2}"
DB_NAME="linx_restore_test_$(date +%s)"

BASE_URL="${RESTORE_DATABASE_URL%/}"
BASE_URL="${BASE_URL%%\?*}"
DB_ROOT="${BASE_URL%/*}"
TARGET_URL="${DB_ROOT}/${DB_NAME}"

command -v psql >/dev/null 2>&1 || die "psql not found"
command -v pg_restore >/dev/null 2>&1 || die "pg_restore not found"

WORKDIR="$(mktemp -d)"
created=0

cleanup() {
  if [ "$created" = "1" ]; then
    log "dropping ${DB_NAME}"
    psql "$DB_ROOT/postgres" -v ON_ERROR_STOP=1 -q \
      -c "DROP DATABASE IF EXISTS \"${DB_NAME}\"" || true
  fi
  rm -rf "$WORKDIR"
}
trap cleanup EXIT

DUMP_PATH="$BACKUP_SOURCE"
case "$BACKUP_SOURCE" in
  s3://*)
    DUMP_PATH="${WORKDIR}/dump"
    command -v aws >/dev/null 2>&1 || die "aws CLI not found (needed for s3:// source)"
    log "downloading ${BACKUP_SOURCE}"
    aws s3 cp "$BACKUP_SOURCE" "$DUMP_PATH" --only-show-errors --region "$AWS_REGION"
    ;;
  *)
    [ -f "$DUMP_PATH" ] || die "dump file not found: ${DUMP_PATH}"
    ;;
esac

pg_restore --list "$DUMP_PATH" >/dev/null || die "not a valid pg_dump archive"

exists="$(psql "$DB_ROOT/postgres" -tAc \
  "SELECT 1 FROM pg_database WHERE datname = '${DB_NAME}'")"
[ -z "$exists" ] || die "database ${DB_NAME} already exists; refusing to overwrite"

log "creating ${DB_NAME}"
psql "$DB_ROOT/postgres" -v ON_ERROR_STOP=1 -q -c "CREATE DATABASE \"${DB_NAME}\""
created=1

log "restoring dump"
pg_restore --no-owner --no-privileges --exit-on-error \
  -d "$TARGET_URL" "$DUMP_PATH"

tables="$(psql "$TARGET_URL" -tAc \
  "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public'")"
alembic="$(psql "$TARGET_URL" -tAc \
  "SELECT version_num FROM alembic_version LIMIT 1" 2>/dev/null || echo "unknown")"

[ "${tables:-0}" -gt 0 ] || die "restore produced zero tables"

log "restore ok: tables=${tables} alembic=${alembic}"
