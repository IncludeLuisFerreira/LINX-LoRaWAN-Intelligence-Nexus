#!/usr/bin/env bash
# Stack local de desenvolvimento ponta-a-ponta do SaaS da LINX.
#
# Sobe, em um comando, todos os containers necessários para usar o produto
# pelo frontend: login local (sem Auth0/Cognito), cadastro de tenant/
# aplicação/dispositivo (control_api -> ChirpStack), telemetria
# (Mosquitto -> routing -> RabbitMQ -> telemetry_consumer -> TimescaleDB) e
# credenciais de integração externa (control_api /credentials).
#
# Uso:
#   scripts/dev-stack.sh up                 # sobe tudo, valida .env e seeda admin
#   scripts/dev-stack.sh down [--volumes]   # derruba (volumes só com --volumes)
#   scripts/dev-stack.sh status             # ps de cada stack
#   scripts/dev-stack.sh logs [serviço]     # logs (segue; serviço opcional)
#   scripts/dev-stack.sh seed               # (re)cria o admin de dev
#   scripts/dev-stack.sh bind-app <app_id>  # sincroniza APP_ID + recria consumer
#   scripts/dev-stack.sh simulate [dev_eui] [app_id]
#                                           # publica uplink MQTT de teste
#   scripts/dev-stack.sh smoke              # health + login + simulação
#
# Variáveis: LINX_NETWORK, LINX_FRONTEND_PORT (8088), LINX_DEV_STATE_DIR,
# DEV_ADMIN_EMAIL/DEV_ADMIN_PASSWORD, VITE_DEV_LOGIN (default true aqui).
#
# Limitações conhecidas (ver docs/superpowers/specs/2026-12-12-dev-stack-local-auth-design.md):
# - integration_edge NÃO sobe (API externa não é necessária para o caminho
#   local). O telemetry_edge roda por tenant no stack client/.
# - O histórico REST do dashboard passa pelo control_api (proxy autenticado
#   que injeta o X-Service-Token do consumer); o token é espelhado de
#   client/.env para linx_core/.env em sync_telemetry_proxy_env.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

NETWORK="${LINX_NETWORK:-linx-network}"
FRONTEND_PORT="${LINX_FRONTEND_PORT:-8088}"
STATE_DIR="${LINX_DEV_STATE_DIR:-${TMPDIR:-/tmp}/opencode/linx-dev}"
CORE_OVERRIDE="$STATE_DIR/core.override.yml"
CLIENT_OVERRIDE="$STATE_DIR/client.override.yml"
INFRA_OVERRIDE="$STATE_DIR/infra.override.yml"

DEV_ADMIN_EMAIL="${DEV_ADMIN_EMAIL:-admin@linx.dev}"
DEV_ADMIN_PASSWORD="${DEV_ADMIN_PASSWORD:-admin12345}"
VITE_DEV_LOGIN="${VITE_DEV_LOGIN:-true}"

INFRA_COMPOSE="infra/docker-compose.yml"
INFRA_ENV="infra/.env"
BASE_COMPOSE="infra/docker-compose.base.yml"
CORE_COMPOSE="linx_core/docker-compose.yml"
CORE_ENV="linx_core/.env"
CLIENT_COMPOSE="client/docker-compose.yml"
CLIENT_ENV="client/.env"

P_INFRA="linx-dev-infra"
P_BASE="linx-dev-base"
P_CORE="linx-dev-core"
P_CLIENT="linx-dev-client"

# ---------------------------------------------------------------------------
# Helpers de saída
# ---------------------------------------------------------------------------
info() { printf '==> %s\n' "$*"; }
warn() { printf 'AVISO: %s\n' "$*" >&2; }
die() {
  printf 'ERRO: %s\n' "$*" >&2
  exit 1
}

# ---------------------------------------------------------------------------
# Compose (cada stack é um projeto isolado na rede externa linx-network)
# ---------------------------------------------------------------------------
compose_infra() {
  docker compose -p "$P_INFRA" --env-file "$INFRA_ENV" \
    -f "$INFRA_COMPOSE" -f "$INFRA_OVERRIDE" "$@"
}
compose_base() {
  docker compose -p "$P_BASE" --env-file "$INFRA_ENV" -f "$BASE_COMPOSE" "$@"
}
compose_core() {
  docker compose -p "$P_CORE" --env-file "$CORE_ENV" \
    -f "$CORE_COMPOSE" -f "$CORE_OVERRIDE" "$@"
}
compose_client() {
  docker compose -p "$P_CLIENT" --env-file "$CLIENT_ENV" \
    -f "$CLIENT_COMPOSE" -f "$CLIENT_OVERRIDE" "$@"
}

require_docker() {
  command -v docker >/dev/null 2>&1 || die "docker não encontrado no PATH."
  docker info >/dev/null 2>&1 ||
    die "Docker não está acessível (daemon parado?). Inicie o Docker e repita."
  docker compose version >/dev/null 2>&1 ||
    die "plugin 'docker compose' (v2) não encontrado."
  command -v python3 >/dev/null 2>&1 || die "python3 não encontrado no PATH."
  command -v openssl >/dev/null 2>&1 ||
    die "openssl não encontrado (necessário para certificados e JWT de dev)."
}

# ---------------------------------------------------------------------------
# Leitura/escrita de arquivos .env (idempotente, com backup .bak)
# ---------------------------------------------------------------------------
env_get() {
  local file="$1" key="$2"
  python3 - "$file" "$key" <<'PY'
import re
import sys

path, key = sys.argv[1], sys.argv[2]
try:
    text = open(path, encoding="utf-8").read()
except FileNotFoundError:
    raise SystemExit(0)
match = re.search(rf'^{re.escape(key)}="(.*?)"\s*$', text, re.S | re.M)
if match:
    print(match.group(1).replace("\\n", "\n"), end="")
    raise SystemExit(0)
match = re.search(rf'^{re.escape(key)}=(.*)$', text, re.M)
if match:
    print(match.group(1).strip(), end="")
PY
}

# Atualiza (ou adiciona) uma chave de linha única. Faz backup .bak e nunca
# toca valores multilinha (ex.: PEM cru em linx_core/.env): nesse caso falha
# pedindo ajuste manual para não corromper o arquivo.
env_set() {
  local file="$1" key="$2" value="$3"
  python3 - "$file" "$key" "$value" <<'PY'
import re
import shutil
import sys

path, key, value = sys.argv[1], sys.argv[2], sys.argv[3]
text = open(path, encoding="utf-8").read()
single = re.compile(rf'^{re.escape(key)}=(?!").*$', re.M)
if single.search(text):
    new_text, count = single.subn(
        lambda _match: key + "=" + value, text
    )
elif re.search(rf'^{re.escape(key)}="', text, re.M):
    sys.stderr.write(
        f"{key} em {path} está em formato multilinha; ajuste manualmente.\n"
    )
    raise SystemExit(1)
else:
    new_text = text
    if new_text and not new_text.endswith("\n"):
        new_text += "\n"
    new_text += f"{key}={value}\n"
    count = 1
if count and new_text != text:
    shutil.copy2(path, path + ".bak")
    open(path, "w", encoding="utf-8").write(new_text)
PY
}

is_placeholder() {
  local value
  value="$(printf '%s' "${1:-}" | tr '[:upper:]' '[:lower:]')"
  case "$value" in
    "" | changeme | change-me | change-me-in-production | replace-me | \
      replace_me | password | secret | todo | test-token | change-me)
      return 0
      ;;
  esac
  return 1
}

ensure_secret() {
  local file="$1" key="$2" value
  value="$(env_get "$file" "$key" || true)"
  if is_placeholder "$value"; then
    value="$(openssl rand -hex 32)"
    env_set "$file" "$key" "$value"
    info "  $key gerado (dev) em $file"
  fi
}

ensure_secret_b64() {
  local file="$1" key="$2" value
  value="$(env_get "$file" "$key" || true)"
  if is_placeholder "$value"; then
    value="$(openssl rand -base64 32)"
    env_set "$file" "$key" "$value"
    info "  $key gerado (dev) em $file"
  fi
}

ensure_key() {
  local file="$1" key="$2" value="$3" current
  current="$(env_get "$file" "$key" || true)"
  if is_placeholder "$current"; then
    env_set "$file" "$key" "$value"
  fi
}

force_key() {
  local file="$1" key="$2" value="$3" current
  current="$(env_get "$file" "$key" || true)"
  if [ "$current" != "$value" ]; then
    env_set "$file" "$key" "$value"
    warn "$key em $file sincronizado com o broker (backup .bak)"
  fi
}

# ---------------------------------------------------------------------------
# Pré-condições: arquivos .env
# ---------------------------------------------------------------------------
require_env_files() {
  local missing=0
  need_env() {
    if [ ! -f "$1" ]; then
      warn "arquivo ausente: $1"
      printf '      crie a partir do exemplo: cp %s %s\n' "$2" "$1" >&2
      missing=1
    fi
  }
  need_env "$INFRA_ENV" "infra/.env.example"
  need_env "$CORE_ENV" "linx_core/.env.example"
  need_env "linx_core/identity_api.env" "linx_core/identity_api.env.example"
  need_env "linx_core/control_api.env" "linx_core/control_api.env.example"
  need_env "$CLIENT_ENV" "client/.env.example"
  [ "$missing" -eq 0 ] || die "configure os arquivos .env acima e repita."
}

check_ports() {
  command -v ss >/dev/null 2>&1 || return 0
  local ports="8080 8090 8883 5672 15672 8000 8001 8002 5432 5433 8011 8014 $FRONTEND_PORT"
  local busy owned port conflicts=""
  busy="$(ss -ltnH 2>/dev/null | awk '{print $4}' |
    sed -n 's/.*:\([0-9]\{2,5\}\)$/\1/p' | sort -u)"
  owned="$(docker ps --filter "name=linx-dev-" --format '{{.Ports}}' 2>/dev/null |
    tr ',' '\n' | sed -n 's/.*:\([0-9]\{2,5\}\)->.*/\1/p' | sort -u)"
  for port in $ports; do
    if printf '%s\n' "$busy" | grep -qx "$port" &&
      ! printf '%s\n' "$owned" | grep -qx "$port"; then
      conflicts="$conflicts $port"
    fi
  done
  [ -z "$conflicts" ] || die \
    "porta(s) em uso por outro processo/stack:$conflicts. Libere-as (docker ps, make dev-status), rode 'make dev-down' de stacks antigas ou ajuste LINX_FRONTEND_PORT."
}

# ---------------------------------------------------------------------------
# Sincronização de ambiente
# ---------------------------------------------------------------------------
RABBIT_USER=""
RABBIT_PASS=""
JWT_PRIVATE_ESC=""
JWT_PUBLIC_ESC=""
MASTER_KEY=""

read_private_key_pem() {
  python3 - "$CORE_ENV" <<'PY'
import re
import sys

text = open(sys.argv[1], encoding="utf-8").read()
match = re.search(r'^JWT_PRIVATE_KEY="(.*?)"\s*$', text, re.S | re.M)
if not match:
    match = re.search(r"^JWT_PRIVATE_KEY=(.*)$", text, re.M)
if not match:
    raise SystemExit(1)
value = match.group(1).strip().replace("\r", "")
print(value.replace("\\n", "\n"), end="")
PY
}

prepare_jwt() {
  local tmpdir priv=""
  tmpdir="$(mktemp -d)"
  if priv="$(read_private_key_pem 2>/dev/null)" && [ -n "$priv" ] &&
    printf '%s\n' "$priv" | openssl pkey -pubout >/dev/null 2>&1; then
    :
  else
    priv=""
  fi
  if [ -z "$priv" ]; then
    info "Geração do par de chaves JWT de dev (RSA 2048; não use em produção)"
    openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 \
      -out "$tmpdir/priv.pem" >/dev/null 2>&1 ||
      die "falha ao gerar a chave privada JWT."
    priv="$(cat "$tmpdir/priv.pem")"
  fi
  printf '%s\n' "$priv" >"$tmpdir/priv.pem"
  openssl pkey -in "$tmpdir/priv.pem" -pubout -out "$tmpdir/pub.pem" \
    >/dev/null 2>&1 || die "falha ao derivar a chave pública JWT."
  JWT_PRIVATE_ESC="$(python3 -c \
    'import sys; p=open(sys.argv[1]).read().strip().replace("\n","\\n"); print(p, end="")' \
    "$tmpdir/priv.pem")"
  JWT_PUBLIC_ESC="$(python3 -c \
    'import sys; p=open(sys.argv[1]).read().strip().replace("\n","\\n"); print(p, end="")' \
    "$tmpdir/pub.pem")"
  rm -rf "$tmpdir"
}

# O mosquitto.passwd é gerado a partir do .env e não é versionado; um arquivo
# antigo (de outra execução/checkout) deixa o broker com senhas diferentes das
# usadas pelo routing/simulação. Só regenera quando a autenticação de probe
# falha (ou o broker ainda não está no ar), e reinicia o broker se necessário.
mqtt_probe_ok() {
  local user pass
  user="$(env_get "$INFRA_ENV" MQTT_CHIRPSTACK_USER || true)"
  pass="$(env_get "$INFRA_ENV" MQTT_CHIRPSTACK_PASSWORD || true)"
  user="${user:-chirpstack}"
  compose_infra exec -T mosquitto mosquitto_pub \
    -h localhost -p 8883 --cafile /mosquitto/certs/ca.crt \
    -u "$user" -P "$pass" -q 1 \
    -t "application/linx-dev-probe/device/probe/event/up" -m '{}' \
    >/dev/null 2>&1
}

sync_mosquitto_passwd() {
  local passwd="infra/configuration/mosquitto/config/mosquitto.passwd"
  local was_running=0
  if compose_infra ps -q mosquitto 2>/dev/null | grep -q .; then
    was_running=1
    if mqtt_probe_ok; then
      return 0
    fi
    info "credenciais MQTT do broker desatualizadas; regenerando mosquitto.passwd"
  fi
  rm -f "$passwd"
  if MQTT_CHIRPSTACK_USER="$(env_get "$INFRA_ENV" MQTT_CHIRPSTACK_USER || true)" \
    MQTT_CHIRPSTACK_PASSWORD="$(env_get "$INFRA_ENV" MQTT_CHIRPSTACK_PASSWORD || true)" \
    MQTT_ROUTING_USER="$(env_get "$INFRA_ENV" MQTT_ROUTING_USER || true)" \
    MQTT_ROUTING_PASSWORD="$(env_get "$INFRA_ENV" MQTT_ROUTING_PASSWORD || true)" \
    MQTT_HEALTHCHECK_USER="$(env_get "$INFRA_ENV" MQTT_HEALTHCHECK_USER || true)" \
    MQTT_HEALTHCHECK_PASSWORD="$(env_get "$INFRA_ENV" MQTT_HEALTHCHECK_PASSWORD || true)" \
    bash infra/scripts/gen-mosquitto-passwd.sh >/dev/null 2>&1; then
    [ "$was_running" -eq 1 ] &&
      compose_infra restart mosquitto >/dev/null 2>&1 || true
  else
    warn "não foi possível regenerar mosquitto.passwd (simulação/uplinks podem falhar na autenticação)"
  fi
}

sync_infra_env() {
  info "Sincronizando $INFRA_ENV (segredos de dev)"
  ensure_secret_b64 "$INFRA_ENV" MQTT_ADMIN_PASSWORD
  ensure_secret_b64 "$INFRA_ENV" MOSQUITTO_TENANT_SECRET
  ensure_secret "$INFRA_ENV" MQTT_CHIRPSTACK_PASSWORD
  ensure_secret "$INFRA_ENV" MQTT_ROUTING_PASSWORD
  ensure_secret "$INFRA_ENV" MQTT_HEALTHCHECK_PASSWORD
  local op
  op="$(env_get "$INFRA_ENV" POSTGRES_PASSWORD || true)"
  [ -n "$op" ] && ! is_placeholder "$op" ||
    die "$INFRA_ENV: POSTGRES_PASSWORD ausente/placeholder (copie de infra/.env.example)."
  # Broker é a fonte da verdade: se a senha do admin for placeholder/ausente,
  # gera uma forte de dev (o telemetry_consumer e o routing rejeitam
  # 'change-me' na RABBIT_URL).
  ensure_secret "$INFRA_ENV" RABBITMQ_ADMIN_PASSWORD
  RABBIT_USER="$(env_get "$INFRA_ENV" RABBITMQ_ADMIN_USER || true)"
  RABBIT_USER="${RABBIT_USER:-linx}"
  RABBIT_PASS="$(env_get "$INFRA_ENV" RABBITMQ_ADMIN_PASSWORD || true)"
  [ -n "$RABBIT_PASS" ] ||
    die "$INFRA_ENV: RABBITMQ_ADMIN_PASSWORD ausente."
}

sync_auth_env() {
  info "Sincronizando chaves JWT/criptografia (identity_api <-> control_api <-> client)"
  prepare_jwt
  env_set "linx_core/identity_api.env" JWT_PRIVATE_KEY "$JWT_PRIVATE_ESC"
  env_set "linx_core/control_api.env" JWT_PUBLIC_KEY "$JWT_PUBLIC_ESC"
  ensure_secret_b64 "linx_core/identity_api.env" APP_KEY_ENCRYPTION_KEY
  MASTER_KEY="$(env_get "linx_core/identity_api.env" APP_KEY_ENCRYPTION_KEY)"
  env_set "$CORE_ENV" APP_KEY_ENCRYPTION_KEY "$MASTER_KEY"
}

sync_core_env() {
  info "Sincronizando $CORE_ENV (tokens do plano de controle e broker)"
  ensure_key "$CORE_ENV" RABBITMQ_ADMIN_USER "$RABBIT_USER"
  force_key "$CORE_ENV" RABBITMQ_ADMIN_PASSWORD "$RABBIT_PASS"
  ensure_key "$CORE_ENV" CHIRPSTACK_USE_TLS false
  ensure_key "$CORE_ENV" RABBITMQ_VHOST /
  ensure_secret "$CORE_ENV" SERVICE_TOKEN
  ensure_secret "$CORE_ENV" APP_SERVICE_TOKEN_PEPPER
  ensure_secret "$CORE_ENV" PROVISIONER_SERVICE_TOKEN
  ensure_secret "$CORE_ENV" NOTIFICATIONS_SERVICE_TOKEN
  ensure_secret "$CORE_ENV" LINX_KEY_PEPPER
  ensure_secret "$CORE_ENV" LINX_ENCRYPTION_KEY
  ensure_secret "$CORE_ENV" EDGE_SERVICE_TOKEN
  ensure_secret "$CORE_ENV" AGENT_REPORT_TOKEN
  ensure_secret "$CORE_ENV" RABBITMQ_TENANT_SECRET
}

sync_client_env() {
  info "Sincronizando $CLIENT_ENV (REST/WS/JWT do dashboard)"
  local rabbit_url
  rabbit_url="$(python3 - "$RABBIT_USER" "$RABBIT_PASS" <<'PY'
import sys
import urllib.parse

user = urllib.parse.quote(sys.argv[1], safe="")
password = urllib.parse.quote(sys.argv[2], safe="")
print(f"amqp://{user}:{password}@rabbitmq:5672/%2f", end="")
PY
)"
  ensure_key "$CLIENT_ENV" BACKEND_URL "http://gateway:8000"
  ensure_key "$CLIENT_ENV" WS_BACKEND_URL "http://telemetry_consumer:8000"
  ensure_key "$CLIENT_ENV" CONTROL_API_URL "http://control_api:8000"
  ensure_key "$CLIENT_ENV" EXT_REDIS_URL "redis://redis:6379/0"
  ensure_key "$CLIENT_ENV" EXT_BACKEND_URL \
    "http://telemetry_edge:8000/api/v1/ext/v1/"
  force_key "$CLIENT_ENV" RABBIT_URL "$rabbit_url"
  force_key "$CLIENT_ENV" JWT_PUBLIC_KEY "$JWT_PUBLIC_ESC"
  ensure_secret "$CLIENT_ENV" TELEMETRY_SERVICE_TOKEN
  local edge_service_token
  edge_service_token="$(env_get "$CORE_ENV" EDGE_SERVICE_TOKEN || true)"
  if is_placeholder "$edge_service_token"; then
    ensure_secret "$CORE_ENV" EDGE_SERVICE_TOKEN
    edge_service_token="$(env_get "$CORE_ENV" EDGE_SERVICE_TOKEN || true)"
  fi
  force_key "$CLIENT_ENV" EDGE_SERVICE_TOKEN "$edge_service_token"
  ensure_secret "$CLIENT_ENV" STREAM_TICKET_SECRET
  ensure_key "$CLIENT_ENV" APP_ID "app-abc123"
  local app_id app_pepper app_service_token
  app_id="$(env_get "$CLIENT_ENV" APP_ID || true)"
  app_pepper="$(env_get "$CORE_ENV" APP_SERVICE_TOKEN_PEPPER || true)"
  app_service_token="$(python3 - "$app_id" "$app_pepper" <<'PY'
import base64
import hashlib
import hmac
import sys

app_id, pepper = sys.argv[1], sys.argv[2]
digest = hmac.new(
    pepper.encode("utf-8"), app_id.encode("utf-8"), hashlib.sha256
).digest()
print(base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii"), end="")
PY
)"
  force_key "$CLIENT_ENV" APP_SERVICE_TOKEN "$app_service_token"
  resolve_dev_db_password
}

# O histórico REST de telemetria passa pelo control_api (proxy autenticado),
# que precisa da URL do consumer e do mesmo TELEMETRY_SERVICE_TOKEN do client.
# Copia só depois de sync_client_env, que gera o token se estiver vazio.
sync_telemetry_proxy_env() {
  local token
  token="$(env_get "$CLIENT_ENV" TELEMETRY_SERVICE_TOKEN || true)"
  if [ -z "$token" ]; then
    return 0
  fi
  ensure_key "$CORE_ENV" TELEMETRY_CONSUMER_URL "http://telemetry_consumer:8000"
  if [ "$(env_get "$CORE_ENV" TELEMETRY_SERVICE_TOKEN || true)" != "$token" ]; then
    env_set "$CORE_ENV" TELEMETRY_SERVICE_TOKEN "$token"
    info "  TELEMETRY_SERVICE_TOKEN espelhado em $CORE_ENV"
  fi
}

# O DB_PASSWORD do client/.env pode ser um placeholder (validadores do
# telemetry_consumer rejeitam). Para não reescrever a senha de um volume já
# existente nem o .env compartilhado com outras stacks, geramos um segredo de
# dev persistido em STATE_DIR/dev.env e o exportamos só para o compose do
# projeto linx-dev-client (volume próprio). LINX_DEV_DB_PASSWORD sobrescreve.
resolve_dev_db_password() {
  local file_password="" state_file="$STATE_DIR/dev.env"
  file_password="$(env_get "$CLIENT_ENV" DB_PASSWORD || true)"
  if [ -n "$file_password" ] && ! is_placeholder "$file_password"; then
    export DB_PASSWORD="$file_password"
    return 0
  fi
  if [ -n "${LINX_DEV_DB_PASSWORD:-}" ]; then
    export DB_PASSWORD="$LINX_DEV_DB_PASSWORD"
  else
    mkdir -p "$STATE_DIR"
    chmod 700 "$STATE_DIR" 2>/dev/null || true
    if [ -f "$state_file" ]; then
      export DB_PASSWORD="$(env_get "$state_file" DEV_DB_PASSWORD || true)"
    else
      export DB_PASSWORD=""
    fi
    if is_placeholder "${DB_PASSWORD:-}"; then
      DB_PASSWORD="$(openssl rand -hex 24)"
      printf 'DEV_DB_PASSWORD=%s\n' "$DB_PASSWORD" >"$state_file"
      chmod 600 "$state_file"
      info "  DB_PASSWORD de dev gerado em $state_file (não altera client/.env)"
    fi
    export DB_PASSWORD
  fi
}

# ---------------------------------------------------------------------------
# Overrides de compose gerados em STATE_DIR (fora do repositório)
# ---------------------------------------------------------------------------
write_overrides() {
  mkdir -p "$STATE_DIR"
  chmod 700 "$STATE_DIR" 2>/dev/null || true
  local ca="$ROOT_DIR/infra/configuration/mosquitto/certs/ca.crt"
  local rabbit_url mqtt_user mqtt_pass
  rabbit_url="$(python3 - "$RABBIT_USER" "$RABBIT_PASS" <<'PY'
import sys
import urllib.parse

user = urllib.parse.quote(sys.argv[1], safe="")
password = urllib.parse.quote(sys.argv[2], safe="")
print(f"amqp://{user}:{password}@rabbitmq:5672/%2f", end="")
PY
)"
  mqtt_user="$(env_get "$INFRA_ENV" MQTT_ROUTING_USER || true)"
  mqtt_pass="$(env_get "$INFRA_ENV" MQTT_ROUTING_PASSWORD || true)"
  mqtt_user="${mqtt_user:-routing}"
  python3 - "$INFRA_OVERRIDE" "$CORE_OVERRIDE" "$CLIENT_OVERRIDE" "$ROOT_DIR" "$ca" \
    "$rabbit_url" "$FRONTEND_PORT" "$MASTER_KEY" "$mqtt_user" "$mqtt_pass" <<'PY'
import sys

(infra_path, core_path, client_path, root, ca, rabbit_url, port, master,
 mqtt_user, mqtt_pass) = sys.argv[1:11]

# O control_api/identity_api falam com o ChirpStack por gRPC (chirpstack:8080)
# e vivem na rede compartilhada; o serviço do infra só está na rede default.
infra = """# Gerado por scripts/dev-stack.sh (linx-dev-infra). NÃO edite.
services:
  chirpstack:
    networks:
      - default
      - linx-network
"""

core = """# Gerado por scripts/dev-stack.sh (linx-dev-core). NÃO edite.
services:
  identity_api:
    environment:
      - CHIRPSTACK_HOST=chirpstack:8080
      - CHIRPSTACK_USE_TLS=false
      - PROVISIONER_GRPC_HOST=docker_provisioner:50052
      - APP_KEY_ENCRYPTION_KEY=__MASTER__
  control_api:
    environment:
      - CHIRPSTACK_HOST=chirpstack:8080
      - CHIRPSTACK_USE_TLS=false
""".replace("__MASTER__", master)

client = """# Gerado por scripts/dev-stack.sh (linx-dev-client). NÃO edite.
services:
  frontend:
    ports:
      - "127.0.0.1:__PORT__:80"
  telemetry_consumer:
    networks:
      - default
      - linx-network
  routing:
    build:
      context: __ROOT__
      dockerfile: middleware/services/routing/Dockerfile
    restart: unless-stopped
    environment:
      - MQTT_BROKER_HOST=mosquitto
      - MQTT_BROKER_PORT=8883
      - MQTT_TLS_ENABLED=true
      - MQTT_CA_CERT=/mosquitto/certs/ca.crt
      - MQTT_TOPIC=application/+/device/+/event/up
      - MQTT_USERNAME=__MQTT_USER__
      - MQTT_PASSWORD=__MQTT_PASS__
      - RABBIT_URL=__RABBIT_URL__
      - RABBIT_EXCHANGE_PREFIX=linx.telemetry
      - RABBIT_AUDIT_QUEUE=linx.telemetry.audit
    volumes:
      - __CA__:/mosquitto/certs/ca.crt:ro
    networks:
      - linx-network
"""
for marker, value in (
    ("__ROOT__", root),
    ("__PORT__", port),
    ("__MQTT_USER__", mqtt_user),
    ("__MQTT_PASS__", mqtt_pass),
    ("__RABBIT_URL__", rabbit_url),
    ("__CA__", ca),
):
    client = client.replace(marker, value)

with open(infra_path, "w", encoding="utf-8") as fh:
    fh.write(infra)
with open(core_path, "w", encoding="utf-8") as fh:
    fh.write(core)
with open(client_path, "w", encoding="utf-8") as fh:
    fh.write(client)
PY
  chmod 600 "$INFRA_OVERRIDE" "$CORE_OVERRIDE" "$CLIENT_OVERRIDE" 2>/dev/null || true
}

# Comandos que não sobem a stack ainda precisam dos overrides para falar com
# os projetos existentes (mesmos nomes de serviço/rede). Recria sem gerar
# segredos novos quando o diretório de estado foi perdido.
ensure_overrides() {
  if [ -f "$INFRA_OVERRIDE" ] && [ -f "$CORE_OVERRIDE" ] &&
    [ -f "$CLIENT_OVERRIDE" ]; then
    return 0
  fi
  RABBIT_USER="$(env_get "$INFRA_ENV" RABBITMQ_ADMIN_USER || true)"
  RABBIT_USER="${RABBIT_USER:-linx}"
  RABBIT_PASS="$(env_get "$INFRA_ENV" RABBITMQ_ADMIN_PASSWORD || true)"
  MASTER_KEY="$(env_get "linx_core/identity_api.env" APP_KEY_ENCRYPTION_KEY || true)"
  write_overrides
}

# ---------------------------------------------------------------------------
# ChirpStack API key (necessária para CRUD de aplicação/dispositivo via UI)
# ---------------------------------------------------------------------------
# A REST API do ChirpStack (8090) não aceita o header Bearer deste compose de
# forma confiável, então não usamos HTTP para validar a chave. Rotacionamos a
# chave só quando o banco do ChirpStack acabou de ser criado (volume novo, sem
# chaves) ou quando não há token utilizável no .env.
chirpstack_db_fresh() {
  local created epoch_created
  created="$(docker volume inspect -f '{{.CreatedAt}}' \
    linx-dev-infra_postgresqldata 2>/dev/null)" || return 1
  epoch_created="$(date -d "$created" +%s 2>/dev/null)" || return 1
  [ $(($(date +%s) - epoch_created)) -lt 300 ]
}

# O compose do infra cria o role `chirpstack` com POSTGRES_PASSWORD do .env,
# mas o chirpstack.toml usa a senha literal "chirpstack" no DSN. Alinhamos o
# role pelo socket local (trust) para não editar arquivos de configuração do
# infra e não depender de um .env antigo. É dev-only e idempotente.
ensure_chirpstack_db_password() {
  local attempt
  for attempt in $(seq 1 15); do
    if compose_infra exec -T postgres psql -U chirpstack -d chirpstack -c \
      "ALTER ROLE chirpstack WITH PASSWORD 'chirpstack'" >/dev/null 2>&1; then
      info "Role chirpstack alinhado ao DSN do chirpstack.toml"
      compose_infra restart chirpstack >/dev/null 2>&1 || true
      return 0
    fi
    sleep 2
  done
  warn "não foi possível alinhar a senha do role chirpstack; se a UI do ChirpStack falhar, veja infra/configuration/chirpstack/chirpstack.toml"
}

ensure_chirpstack_token() {
  local token attempt output
  token="$(env_get "$CORE_ENV" CHIRPSTACK_API_TOKEN || true)"
  if ! is_placeholder "$token" && ! chirpstack_db_fresh &&
    [ "${LINX_DEV_NEW_CHIRPSTACK_KEY:-0}" != "1" ]; then
    info "CHIRPSTACK_API_TOKEN existente mantido (LINX_DEV_NEW_CHIRPSTACK_KEY=1 força nova chave)"
    return 0
  fi
  info "Criando API key do ChirpStack (necessária para criar apps/devices pela UI)"
  token=""
  for attempt in $(seq 1 45); do
    if output="$(compose_infra exec -T chirpstack chirpstack \
      --config /etc/chirpstack create-api-key \
      --name "linx-dev-$(date +%s)-$attempt" 2>/dev/null)"; then
      token="$(printf '%s\n' "$output" | sed -n 's/^token: *//p' | head -1 |
        tr -d '\r')"
      [ -n "$token" ] && break
    fi
    sleep 2
  done
  [ -n "$token" ] || die \
    "não foi possível criar a API key do ChirpStack. Abra http://localhost:8080 (admin/admin), crie uma API key e defina CHIRPSTACK_API_TOKEN em $CORE_ENV."
  env_set "$CORE_ENV" CHIRPSTACK_API_TOKEN "$token"
  info "CHIRPSTACK_API_TOKEN atualizado em $CORE_ENV"
}

# ---------------------------------------------------------------------------
# Comandos
# ---------------------------------------------------------------------------
dev_up() {
  require_docker
  require_env_files
  check_ports

  info "Garantindo a rede '$NETWORK'"
  bash scripts/bootstrap-network.sh "$NETWORK"

  info "Gerando certificados TLS do Mosquitto (idempotente)"
  bash infra/scripts/gen-mosquitto-certs.sh

  sync_infra_env
  sync_mosquitto_passwd
  sync_auth_env
  sync_core_env
  sync_client_env
  sync_telemetry_proxy_env
  write_overrides

  info "Construindo imagem mínima de tenant (linx-tenant-app:latest)"
  docker build -q -t linx-tenant-app:latest client/tenant_app >/dev/null ||
    die "falha no build de client/tenant_app."

  info "Subindo infraestrutura (ChirpStack, MQTT TLS, Postgres, Redis)"
  compose_infra up -d --wait --wait-timeout 240

  ensure_chirpstack_db_password
  ensure_chirpstack_token

  info "Subindo RabbitMQ (node único da base; Postgres/Redis/Mosquitto da base ficam de fora)"
  compose_base up -d --wait --wait-timeout 180 rabbitmq

  info "Subindo o plano de controle (identity_api, control_api, gateway, workers)"
  # integration_edge fica de fora; o telemetry_edge roda no stack client/.
  compose_core rm -sf integration_edge >/dev/null 2>&1 || true
  compose_core up -d --build --wait --wait-timeout 420 \
    db redis identity_api control_api notifications_api docker_provisioner \
    jobs_worker jobs_status_worker gateway

  info "Subindo o stack do cliente (TimescaleDB, telemetry_consumer, telemetry_edge, routing, frontend)"
  VITE_DEV_LOGIN="$VITE_DEV_LOGIN" compose_client up -d --build --wait \
    --wait-timeout 420 timescaledb telemetry_consumer telemetry_edge frontend routing
  # O `up` do infra recria os init one-shot do Mosquitto, e o broker reinicia;
  # o routing pode ficar com o cliente MQTT velho sem reconectar. Recriá-lo
  # garante a inscrição no tópico de uplinks antes de dev-simulate/dev-smoke.
  compose_client up -d --no-deps --force-recreate routing >/dev/null 2>&1 ||
    warn "não foi possível recriar o routing; simulate pode falhar até reiniciá-lo"

  dev_seed

  info "Stack de dev pronta."
  cat <<EOF

  Frontend (login local):  http://127.0.0.1:${FRONTEND_PORT}
  Credenciais:             ${DEV_ADMIN_EMAIL} / ${DEV_ADMIN_PASSWORD}
  Gateway / docs:          http://127.0.0.1:8000/docs
  ChirpStack UI:           http://127.0.0.1:8080 (admin/admin)
  RabbitMQ (management):   http://127.0.0.1:15672
  TimescaleDB (por-app):   127.0.0.1:5433

  Teste ponta-a-ponta:
    1. Abra o frontend e faça login com as credenciais acima.
    2. Crie um tenant e uma aplicação (usa o ChirpStack).
    3. Anote o APP_ID e rode: make dev-bind-app APP_ID=<app_id>
    4. Cadastre o dispositivo/sensor na UI.
    5. Publique telemetria: make dev-simulate DEV_EUI=<dev_eui>
    6. Crie credenciais de integração externa na tela da aplicação.

  Aviso: VITE_DEV_LOGIN=true é só para desenvolvimento local; nunca publique
  uma imagem do frontend com essa flag.

  Limitação: integration_edge não sobe (API externa); o telemetry_edge do
  tenant sobe no stack client/. Veja 'make help'.
EOF
}

dev_down() {
  require_docker
  ensure_overrides
  local remove_volumes=()
  [ "${1:-}" = "--volumes" ] && remove_volumes=(--volumes)
  compose_client down "${remove_volumes[@]}" 2>/dev/null || true
  compose_core down "${remove_volumes[@]}" 2>/dev/null || true
  compose_base down "${remove_volumes[@]}" 2>/dev/null || true
  compose_infra down "${remove_volumes[@]}" 2>/dev/null || true
  info "Ambiente derrubado. Volumes: $(
    [ "${#remove_volumes[@]}" -gt 0 ] && echo removidos || echo preservados
  )"
}

dev_status() {
  require_docker
  ensure_overrides
  local name spec
  for name in infra base core client; do
    printf '\n--- %s\n' "linx-dev-$name"
    case "$name" in
      infra) compose_infra ps --format 'table {{.Name}}\t{{.Service}}\t{{.Status}}\t{{.Ports}}' 2>/dev/null || true ;;
      base) compose_base ps --format 'table {{.Name}}\t{{.Service}}\t{{.Status}}\t{{.Ports}}' 2>/dev/null || true ;;
      core) compose_core ps --format 'table {{.Name}}\t{{.Service}}\t{{.Status}}\t{{.Ports}}' 2>/dev/null || true ;;
      client)
        if [ -f "$CLIENT_OVERRIDE" ]; then
          compose_client ps --format 'table {{.Name}}\t{{.Service}}\t{{.Status}}\t{{.Ports}}' 2>/dev/null || true
        else
          echo "(override ausente; rode 'make dev-up')"
        fi
        ;;
    esac
  done
}

dev_logs() {
  require_docker
  ensure_overrides
  local service="${1:-}"
  if [ -n "$service" ]; then
    case "$service" in
      chirpstack | mosquitto | postgres | redis | chirpstack-gateway-bridge | \
        chirpstack-rest-api)
        compose_infra logs -f --tail=100 "$service"
        ;;
      rabbitmq) compose_base logs -f --tail=100 rabbitmq ;;
      db | identity_api | control_api | gateway | notifications_api | \
        docker_provisioner | jobs_worker | jobs_status_worker)
        compose_core logs -f --tail=100 "$service"
        ;;
      timescaledb | telemetry_consumer | telemetry_edge | frontend | routing)
        compose_client logs -f --tail=100 "$service"
        ;;
      *) die "serviço desconhecido: $service" ;;
    esac
    return 0
  fi
  trap 'kill $(jobs -p) 2>/dev/null || true' INT TERM
  compose_infra logs -f --tail=50 &
  compose_base logs -f --tail=50 &
  compose_core logs -f --tail=50 &
  compose_client logs -f --tail=50 &
  wait
}

dev_seed() {
  require_docker
  ensure_overrides
  info "Executando seed do admin de dev ($DEV_ADMIN_EMAIL)"
  compose_core exec -T \
    -e DEV_ADMIN_EMAIL="$DEV_ADMIN_EMAIL" \
    -e DEV_ADMIN_PASSWORD="$DEV_ADMIN_PASSWORD" \
    identity_api python -m identity_api.seed_dev_admin ||
    die "seed falhou (o identity_api está no ar? veja 'make dev-status' / 'make dev-logs identity_api')."
}

wait_for_consumer() {
  local deadline=$((SECONDS + ${1:-60}))
  while [ "$SECONDS" -lt "$deadline" ]; do
    if [ "$(http_status "http://127.0.0.1:8011/health")" = "200" ]; then
      return 0
    fi
    sleep 2
  done
  return 1
}

dev_bind_app() {
  local app_id="${1:-}"
  [ -n "$app_id" ] || die "uso: make dev-bind-app APP_ID=<app_id>"
  require_docker
  ensure_overrides
  env_set "$CLIENT_ENV" APP_ID "$app_id"
  resolve_dev_db_password
  info "APP_ID=$app_id gravado em $CLIENT_ENV; recriando telemetry_consumer"
  compose_client up -d --no-deps --force-recreate telemetry_consumer ||
    die "falha ao recriar o telemetry_consumer."
  wait_for_consumer 60 ||
    warn "telemetry_consumer ainda não está saudável; aguarde antes de simular ('make dev-status')."
  info "Pronto. O routing é agnóstico de app_id; não precisa recriar."
}

dev_simulate() {
  local dev_eui="${1:-70b3d57ed0000001}"
  local app_id="${2:-}"
  require_docker
  ensure_overrides
  [ -n "$app_id" ] || app_id="$(env_get "$CLIENT_ENV" APP_ID || true)"
  [ -n "$app_id" ] || die "APP_ID ausente em $CLIENT_ENV (rode 'make dev-up' ou 'make dev-bind-app')."

  local mqtt_user mqtt_pass
  mqtt_user="$(env_get "$INFRA_ENV" MQTT_CHIRPSTACK_USER || true)"
  mqtt_pass="$(env_get "$INFRA_ENV" MQTT_CHIRPSTACK_PASSWORD || true)"
  mqtt_user="${mqtt_user:-chirpstack}"
  local payload
  payload="$(python3 - "$app_id" "$dev_eui" <<'PY'
import json
import sys
from datetime import datetime, timezone

app_id, dev_eui = sys.argv[1], sys.argv[2]
now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
print(json.dumps({
    "deviceInfo": {"devEui": dev_eui, "applicationId": app_id},
    "object": {"temperature": 23.5, "humidity": 61, "simulated": True},
    "time": now,
    "rxInfo": [{"rssi": -72, "snr": 7.5}],
}), end="")
PY
)"

  info "Publicando uplink MQTT de teste (app=$app_id dev_eui=$dev_eui)"
  wait_for_consumer 30 ||
    warn "telemetry_consumer não respondeu /health; a mensagem pode não ser consumida."

  local db_user db_name count="" send attempt
  db_user="$(env_get "$CLIENT_ENV" DB_USER || true)"
  db_name="$(env_get "$CLIENT_ENV" DB_NAME || true)"
  db_user="${db_user:-tenant}"
  db_name="${db_name:-tenantdb}"
  for send in 1 2 3; do
    compose_infra exec -T mosquitto mosquitto_pub \
      -h localhost -p 8883 --cafile /mosquitto/certs/ca.crt \
      -u "$mqtt_user" -P "$mqtt_pass" -q 1 \
      -t "application/$app_id/device/$dev_eui/event/up" -m "$payload" ||
      die "mosquitto_pub falhou (stack no ar? veja 'make dev-status')."
    for attempt in $(seq 1 15); do
      count="$(compose_client exec -T timescaledb psql -U "$db_user" -d "$db_name" \
        -tAc "SELECT count(*) FROM telemetry WHERE dev_eui = '$dev_eui'" \
        2>/dev/null | tr -d '[:space:]')"
      if [ "${count:-0}" -gt 0 ]; then
        info "Telemetria persistida no TimescaleDB (dev_eui=$dev_eui, pontos=$count)"
        return 0
      fi
      sleep 1
    done
    [ "$send" -lt 3 ] && warn "uplink não apareceu no TimescaleDB; reenviando (tentativa $((send + 1))/3)"
  done
  die "o uplink foi publicado, mas nada apareceu em telemetry. Verifique 'make dev-logs routing' e 'make dev-logs telemetry_consumer' (APP_ID do consumer = APP_ID da aplicação?)."
}

http_status() {
  curl -s -o /dev/null -w '%{http_code}' -m 5 "$1" 2>/dev/null || echo "000"
}

dev_smoke() {
  require_docker
  ensure_overrides
  local failures=0
  check() {
    local name="$1" url="$2" code
    code="$(http_status "$url")"
    case "$code" in
      200 | 204 | 301 | 302 | 401) printf '  OK   %-20s %s (%s)\n' "$name" "$url" "$code" ;;
      *)
        printf '  FAIL %-20s %s (%s)\n' "$name" "$url" "$code"
        failures=$((failures + 1))
        ;;
    esac
  }
  info "Health dos serviços"
  check gateway "http://127.0.0.1:8000/healthz"
  check identity_api "http://127.0.0.1:8001/health"
  check control_api "http://127.0.0.1:8002/health"
  check telemetry_consumer "http://127.0.0.1:8011/health"
  check frontend "http://127.0.0.1:${FRONTEND_PORT}/"
  check chirpstack "http://127.0.0.1:8080/"
  check rabbitmq "http://127.0.0.1:15672/"

  info "Login local (POST /api/v1/auth/login via gateway)"
  local code
  code="$(curl -s -o /dev/null -w '%{http_code}' -m 5 \
    -X POST "http://127.0.0.1:8000/api/v1/auth/login" \
    -H 'Content-Type: application/json' \
    -d "{\"email\":\"$DEV_ADMIN_EMAIL\",\"password\":\"$DEV_ADMIN_PASSWORD\"}")"
  if [ "$code" = "200" ]; then
    printf '  OK   login admin (%s)\n' "$code"
  else
    printf '  FAIL login admin (%s) — rode make dev-seed\n' "$code"
    failures=$((failures + 1))
  fi

  check telemetry_edge "http://127.0.0.1:8014/healthz"

  dev_simulate
  [ "$failures" -eq 0 ] ||
    die "$failures verificação(ões) falharam. Veja 'make dev-status' e 'make dev-logs'."
  info "Smoke test concluído sem falhas."
}

usage() {
  awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' \
    "${BASH_SOURCE[0]}"
}

cmd="${1:-help}"
shift || true
case "$cmd" in
  up) dev_up ;;
  down) dev_down "$@" ;;
  status) dev_status ;;
  logs) dev_logs "${1:-}" ;;
  seed) dev_seed ;;
  bind-app) dev_bind_app "${1:-}" ;;
  simulate) dev_simulate "${1:-}" "${2:-}" ;;
  smoke) dev_smoke ;;
  help | -h | --help) usage ;;
  *) usage; die "comando desconhecido: $cmd" ;;
esac
