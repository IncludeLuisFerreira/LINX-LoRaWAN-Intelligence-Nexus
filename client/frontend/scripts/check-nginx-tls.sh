#!/usr/bin/env sh
# Valida o config da borda HTTPS do dashboard (client/frontend/nginx-tls.conf).
#
# 1) checa diretivas obrigatórias (redirect 80->443, ACME webroot, TLS, HSTS,
#    proxy para o serviço `frontend` e repasse de Upgrade para WSS);
# 2) gera um certificado autoassinado descartável e roda `nginx -t` na imagem
#    oficial, garantindo que a sintaxe é válida sem depender de cert real.
#
# Uso: client/frontend/scripts/check-nginx-tls.sh [--static-only] [imagem]
#   --static-only  só checa as diretivas (útil sem daemon Docker).
set -eu

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
CONFIG="$SCRIPT_DIR/../nginx-tls.conf"
STATIC_ONLY=0
if [ "${1:-}" = "--static-only" ]; then
  STATIC_ONLY=1
  shift
fi
IMAGE="${1:-nginx:1.27-alpine}"

[ -f "$CONFIG" ] || {
  echo "FALHA: $CONFIG não encontrado." >&2
  exit 1
}

assert_contains() {
  if ! grep -qF "$1" "$CONFIG"; then
    echo "FALHA: nginx-tls.conf não contém: $1" >&2
    exit 1
  fi
}

assert_contains 'listen 80;'
assert_contains 'location /.well-known/acme-challenge/'
assert_contains 'root /var/www/certbot;'
assert_contains 'return 301 https://$host$request_uri;'
assert_contains 'listen 443 ssl;'
assert_contains 'ssl_certificate     /etc/nginx/certs/fullchain.pem;'
assert_contains 'ssl_certificate_key /etc/nginx/certs/privkey.pem;'
assert_contains 'Strict-Transport-Security'
assert_contains 'resolver 127.0.0.11'
assert_contains 'set $frontend "frontend:80";'
assert_contains 'proxy_set_header X-Forwarded-Proto https;'
assert_contains 'map $http_upgrade $connection_upgrade'
assert_contains 'map $uri $access_loggable {'
assert_contains '~^/ws/ 0;'
if ! grep -Eq '^[[:space:]]*ssl_protocols[[:space:]]+TLSv1\.3;[[:space:]]*$' "$CONFIG"; then
  echo "FALHA: nginx-tls.conf não força somente TLSv1.3." >&2
  exit 1
fi
if grep -Eq '^[[:space:]]*ssl_protocols[[:space:]].*TLSv1\.2' "$CONFIG"; then
  echo "FALHA: nginx-tls.conf ainda aceita TLSv1.2." >&2
  exit 1
fi
log_lines="$(grep -cF 'access_log /var/log/nginx/access.log combined if=$access_loggable;' "$CONFIG" || true)"
if [ "$log_lines" -ne 2 ]; then
  echo "FALHA: access log do /ws não está suprimido nos dois servers." >&2
  exit 1
fi

if [ "$STATIC_ONLY" -eq 1 ]; then
  echo "OK: diretivas obrigatórias presentes (nginx -t ignorado)."
  exit 0
fi

command -v openssl >/dev/null 2>&1 || {
  echo "FALHA: openssl não encontrado." >&2
  exit 1
}
command -v docker >/dev/null 2>&1 || {
  echo "FALHA: docker não encontrado." >&2
  exit 1
}
command -v timeout >/dev/null 2>&1 || {
  echo "FALHA: timeout (coreutils) não encontrado." >&2
  exit 1
}

TMP="$(mktemp -d)"
CONTAINER="nginx-tls-check-$$"
cleanup() {
  docker rm -f "$CONTAINER" >/dev/null 2>&1 || true
  rm -rf "$TMP"
}
trap cleanup EXIT INT TERM

openssl req -x509 -nodes -newkey rsa:2048 -days 1 \
  -subj "/CN=nginx-tls-check" \
  -keyout "$TMP/privkey.pem" \
  -out "$TMP/fullchain.pem" >/dev/null 2>&1

echo "Rodando 'nginx -t' com certificado descartável ($IMAGE)..."
if docker run --rm \
  -v "$CONFIG:/etc/nginx/conf.d/default.conf:ro" \
  -v "$TMP:/etc/nginx/certs:ro" \
  "$IMAGE" nginx -t; then
  echo "OK: config da borda TLS válido."
else
  echo "FALHA: 'nginx -t' reprovou o config da borda TLS." >&2
  exit 1
fi

echo "Subindo nginx efêmero para validar o handshake TLS..."
if ! docker run -d --rm --name "$CONTAINER" \
  -p "127.0.0.1::443" \
  -v "$CONFIG:/etc/nginx/conf.d/default.conf:ro" \
  -v "$TMP:/etc/nginx/certs:ro" \
  "$IMAGE" >/dev/null; then
  echo "FALHA: não foi possível subir o nginx efêmero." >&2
  exit 1
fi

PORT="$(docker port "$CONTAINER" 443/tcp | head -n1 | awk -F: '{print $NF}')"
if [ -z "$PORT" ]; then
  echo "FALHA: porta publicada do nginx efêmero não encontrada." >&2
  exit 1
fi

TLS13_OUT=""
DEADLINE=$(($(date +%s) + 15))
while [ "$(date +%s)" -lt "$DEADLINE" ]; do
  TLS13_OUT="$(timeout 2 openssl s_client \
    -connect "127.0.0.1:$PORT" \
    -servername localhost \
    -tls1_3 \
    -brief \
    -no_ign_eof </dev/null 2>&1 || true)"
  if printf '%s\n' "$TLS13_OUT" | grep -q 'Protocol version: TLSv1.3'; then
    break
  fi
  sleep 0.5
done

if ! printf '%s\n' "$TLS13_OUT" | grep -q 'Protocol version: TLSv1.3'; then
  echo "FALHA: handshake TLS 1.3 não concluiu na borda." >&2
  printf '%s\n' "$TLS13_OUT" >&2
  exit 1
fi

TLS12_OUT="$(timeout 5 openssl s_client \
  -connect "127.0.0.1:$PORT" \
  -servername localhost \
  -tls1_2 \
  -brief \
  -no_ign_eof </dev/null 2>&1 || true)"

if printf '%s\n' "$TLS12_OUT" | grep -q 'Protocol version: TLSv1.2'; then
  echo "FALHA: a borda aceitou handshake TLS 1.2." >&2
  printf '%s\n' "$TLS12_OUT" >&2
  exit 1
fi

if ! printf '%s\n' "$TLS12_OUT" | grep -Eq \
  'alert protocol version|no protocols available|unsupported protocol|handshake failure'; then
  echo "FALHA: probe TLS 1.2 não foi rejeitado por versão de protocolo." >&2
  printf '%s\n' "$TLS12_OUT" >&2
  exit 1
fi

echo "OK: TLS 1.3 aceito; TLS 1.2 rejeitado."
