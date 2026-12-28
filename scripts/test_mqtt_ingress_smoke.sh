#!/usr/bin/env bash
# Teste de fumaça real do caminho de ingestão MQTT (#441):
# broker Mosquitto com TLS 8883, auth/ACL e plugin dynsec.
# Requer Docker com daemon acessível. Não usa segredos reais.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TMP="$(mktemp -d)"
NET="linx-mqtt-smoke-$$"
BROKER="mosquitto-smoke-$$"
CONF_DIR="$TMP/config"
CERT_DIR="$TMP/certs"
DATA_DIR="$TMP/data"
mkdir -p "$CONF_DIR" "$CERT_DIR" "$DATA_DIR"

cleanup() {
  docker rm -f "$BROKER" >/dev/null 2>&1 || true
  docker network rm "$NET" >/dev/null 2>&1 || true
  rm -rf "$TMP" 2>/dev/null || {
    docker run --rm -v "$TMP:/cleanup" eclipse-mosquitto:2 rm -rf /cleanup/* >/dev/null 2>&1 || true
    rm -rf "$TMP" 2>/dev/null || true
  }
}
trap cleanup EXIT

MQTT_TLS_CERT_DIR="$CERT_DIR" \
MQTT_TLS_CA_KEY_DIR="$TMP/private" \
MQTT_TLS_HOST=mosquitto \
  bash "$ROOT/infra/scripts/gen-mosquitto-certs.sh" >/dev/null

cp "$ROOT/infra/configuration/mosquitto/config/mosquitto.conf" "$CONF_DIR/"
cp "$ROOT/infra/configuration/mosquitto/config/mosquitto.acl" "$CONF_DIR/"

docker run --rm -v "$CONF_DIR:/cfg" eclipse-mosquitto:2 sh -eu -c '
  mosquitto_passwd -c -b /cfg/mosquitto.passwd chirpstack smoke-chirpstack-pass
  mosquitto_passwd -b /cfg/mosquitto.passwd routing smoke-routing-pass
  mosquitto_passwd -b /cfg/mosquitto.passwd healthcheck smoke-health-pass
'
printf 'smoke-admin-pass-123456\nsmoke-admin-pass-123456\n' | \
  docker run --rm -i -v "$DATA_DIR:/mosquitto/data" eclipse-mosquitto:2 \
  sh -eu -c 'mosquitto_ctrl dynsec init /mosquitto/data/dynamic-security.json linx-admin'
docker run --rm -v "$CONF_DIR:/cfg" -v "$CERT_DIR:/certs" -v "$DATA_DIR:/data" \
  eclipse-mosquitto:2 sh -eu -c '
    chmod 0644 /cfg/* /certs/*.crt
    chown 1883:1883 /certs/server.key /data
    chmod 0640 /certs/server.key
    chown 1883:1883 /data/* 2>/dev/null || true
    chmod 0660 /data/* 2>/dev/null || true
  '

docker network create "$NET" >/dev/null
docker run -d --name "$BROKER" --network "$NET" --network-alias mosquitto \
  -v "$CONF_DIR:/mosquitto/config:ro" \
  -v "$CERT_DIR:/mosquitto/certs:ro" \
  -v "$DATA_DIR:/mosquitto/data" \
  eclipse-mosquitto:2 >/dev/null

run_client() {
  docker run --rm --network "$NET" -v "$CERT_DIR:/certs:ro" \
    eclipse-mosquitto:2 "$@"
}

ready=0
for _ in $(seq 1 30); do
  if run_client mosquitto_sub -h mosquitto -p 8883 --cafile /certs/ca.crt \
      -u healthcheck -P smoke-health-pass -t '$SYS/broker/uptime' \
      -C 1 -W 2 >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 1
done
if [ "$ready" -ne 1 ]; then
  echo "ERROR: broker MQTT não ficou pronto" >&2
  docker logs "$BROKER" >&2 || true
  exit 1
fi

# 1. Anônimo deve ser recusado.
if run_client mosquitto_sub -h mosquitto -p 8883 --cafile /certs/ca.crt \
    -t '$SYS/broker/uptime' -C 1 -W 3 >/dev/null 2>&1; then
  echo "FAIL: conexão anônima aceita" >&2
  exit 1
fi

# 2. chirpstack publica uplink e routing (somente leitura) recebe.
run_client mosquitto_sub -h mosquitto -p 8883 --cafile /certs/ca.crt \
  -u routing -P smoke-routing-pass -t 'application/+/device/+/event/up' \
  -C 1 -W 10 > "$TMP/received.json" &
sub_pid=$!
sleep 2
run_client mosquitto_pub -h mosquitto -p 8883 --cafile /certs/ca.crt \
  -u chirpstack -P smoke-chirpstack-pass -q 1 \
  -t 'application/smoke/device/dev1/event/up' -m '{"smoke":true}'
wait "$sub_pid"
grep -q '"smoke":true' "$TMP/received.json"

# 3. routing não pode publicar (ACL read-only): chirpstack não recebe forja.
run_client mosquitto_sub -h mosquitto -p 8883 --cafile /certs/ca.crt \
  -u chirpstack -P smoke-chirpstack-pass -t 'application/forged/#' \
  -C 1 -W 4 > "$TMP/forged.txt" 2>/dev/null &
forged_pid=$!
sleep 1
run_client mosquitto_pub -h mosquitto -p 8883 --cafile /certs/ca.crt \
  -u routing -P smoke-routing-pass -q 1 \
  -t 'application/forged/device/dev1/event/up' -m '{"forged":true}' \
  >/dev/null 2>&1 || true
wait "$forged_pid" 2>/dev/null || true
if [ -s "$TMP/forged.txt" ]; then
  echo "FAIL: usuário routing conseguiu publicar" >&2
  exit 1
fi

# 4. Dynamic Security real: admin cria role/client; tenant só acessa o próprio app.
run_ctrl() {
  docker run --rm --network "$NET" -v "$CERT_DIR:/certs:ro" \
    eclipse-mosquitto:2 mosquitto_ctrl -h mosquitto -p 8883 \
    --cafile /certs/ca.crt -u linx-admin -P smoke-admin-pass-123456 "$@"
}
run_ctrl dynsec createRole smoke-role >/dev/null
run_ctrl dynsec addRoleACL smoke-role subscribePattern 'application/smoke/#' allow >/dev/null
run_ctrl dynsec addRoleACL smoke-role publishClientSend 'application/smoke/device/#' allow >/dev/null
run_ctrl dynsec createClient smoke-tenant -p smoke-tenant-pass >/dev/null
run_ctrl dynsec addClientRole smoke-tenant smoke-role >/dev/null

run_client mosquitto_sub -h mosquitto -p 8883 --cafile /certs/ca.crt \
  -u chirpstack -P smoke-chirpstack-pass -t 'application/smoke/#' \
  -C 1 -W 8 > "$TMP/dynsec-ok.txt" &
dyn_ok_pid=$!
sleep 1
run_client mosquitto_pub -h mosquitto -p 8883 --cafile /certs/ca.crt \
  -u smoke-tenant -P smoke-tenant-pass -q 1 \
  -t 'application/smoke/device/dev2/event/up' -m '{"dynsec":true}'
wait "$dyn_ok_pid"
grep -q '"dynsec":true' "$TMP/dynsec-ok.txt"

run_client mosquitto_sub -h mosquitto -p 8883 --cafile /certs/ca.crt \
  -u chirpstack -P smoke-chirpstack-pass -t 'application/denied/#' \
  -C 1 -W 4 > "$TMP/dynsec-denied.txt" 2>/dev/null &
dyn_deny_pid=$!
sleep 1
run_client mosquitto_pub -h mosquitto -p 8883 --cafile /certs/ca.crt \
  -u smoke-tenant -P smoke-tenant-pass -q 1 \
  -t 'application/denied/device/dev2/event/up' -m '{"denied":true}' \
  >/dev/null 2>&1 || true
wait "$dyn_deny_pid" 2>/dev/null || true
if [ -s "$TMP/dynsec-denied.txt" ]; then
  echo "FAIL: tenant dynsec publicou fora do próprio app" >&2
  exit 1
fi

echo "OK: Mosquitto real validou TLS 8883, auth, ACL e dynsec"
