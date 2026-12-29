#!/usr/bin/env bash
# Gera CA + certificado TLS do Redis/Sentinel (ADR 0006, #454).
#
# Uso:
#   infra/scripts/gen-redis-certs.sh
#   kubectl -n linx create secret generic redis-tls \
#     --from-file=ca.crt=... --from-file=tls.crt=... --from-file=tls.key=...
#
# Arquivos gerados (NÃO versionados; .gitignore): infra/configuration/redis/certs/
# {ca.crt,ca.key,tls.crt,tls.key}. FORCE=1 regenera tudo.
set -euo pipefail
umask 077

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CERT_DIR="${REDIS_TLS_CERT_DIR:-$SCRIPT_DIR/../configuration/redis/certs}"
CERT_DAYS="${REDIS_TLS_DAYS:-365}"
SAN="${REDIS_TLS_SAN:-DNS:localhost,DNS:redis,DNS:redis-headless,DNS:redis-sentinel,DNS:redis-sentinel-headless,DNS:redis-0.redis-headless.linx.svc.cluster.local,DNS:redis-1.redis-headless.linx.svc.cluster.local,DNS:redis-2.redis-headless.linx.svc.cluster.local,DNS:redis-sentinel-0.redis-sentinel-headless.linx.svc.cluster.local,DNS:redis-sentinel-1.redis-sentinel-headless.linx.svc.cluster.local,DNS:redis-sentinel-2.redis-sentinel-headless.linx.svc.cluster.local,IP:127.0.0.1}"

command -v openssl >/dev/null 2>&1 || { echo "ERROR: openssl não encontrado." >&2; exit 1; }
mkdir -p "$CERT_DIR"
chmod 0755 "$CERT_DIR"

if [ -f "$CERT_DIR/ca.crt" ] && [ -f "$CERT_DIR/tls.crt" ] && [ -f "$CERT_DIR/tls.key" ] && [ "${FORCE:-0}" != "1" ]; then
  echo "Certificados TLS do Redis já existem em $CERT_DIR (use FORCE=1 para regenerar)."
  exit 0
fi

openssl req -x509 -newkey rsa:2048 -nodes \
  -keyout "$CERT_DIR/ca.key" -out "$CERT_DIR/ca.crt" -days "$CERT_DAYS" \
  -subj "/C=BR/ST=SP/L=Sao Paulo/O=LINX/CN=LINX Redis CA"
openssl req -new -newkey rsa:2048 -nodes \
  -keyout "$CERT_DIR/tls.key" -out "$CERT_DIR/tls.csr" \
  -subj "/C=BR/ST=SP/L=Sao Paulo/O=LINX/CN=redis.linx.svc.cluster.local"
openssl x509 -req -in "$CERT_DIR/tls.csr" \
  -CA "$CERT_DIR/ca.crt" -CAkey "$CERT_DIR/ca.key" -CAcreateserial \
  -out "$CERT_DIR/tls.crt" -days "$CERT_DAYS" -extfile <(
    printf 'subjectAltName=%s\n' "$SAN"
    printf 'basicConstraints=critical,CA:FALSE\n'
    printf 'keyUsage=critical,digitalSignature,keyEncipherment\n'
    printf 'extendedKeyUsage=serverAuth,clientAuth\n'
  )
rm -f "$CERT_DIR/tls.csr" "$CERT_DIR/ca.srl"
chmod 0600 "$CERT_DIR/ca.key" "$CERT_DIR/tls.key"
chmod 0644 "$CERT_DIR/ca.crt" "$CERT_DIR/tls.crt"
echo "Certificados Redis gerados em $CERT_DIR (NÃO versionar)."
echo "Crie o Secret:"
echo "  kubectl -n linx create secret generic redis-tls --from-file=ca.crt=$CERT_DIR/ca.crt --from-file=tls.crt=$CERT_DIR/tls.crt --from-file=tls.key=$CERT_DIR/tls.key"
