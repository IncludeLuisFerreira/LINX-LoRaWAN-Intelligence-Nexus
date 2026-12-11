#!/usr/bin/env bash
# Inicializa o estado do plugin Dynamic Security do Mosquitto (issue #255).
#
# Cria infra/configuration/mosquitto/data/dynamic-security.json com um usuário
# administrativo do dynsec (usado pelo control_api para provisionar clients de
# tenant). É idempotente: se o JSON já existe, não faz nada.
#
# Uso:
#   MQTT_ADMIN_PASSWORD=... infra/scripts/gen-mosquitto-dynsec.sh
#
# Em dev, usa um default claramente marcado. Em produção, exija a senha via
# ambiente. O arquivo gerado NÃO é versionado (.gitignore).
set -euo pipefail

CONFIG_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../configuration/mosquitto" && pwd)"
DATA_DIR="${CONFIG_DIR}/data"
STATE_FILE="${DATA_DIR}/dynamic-security.json"

ADMIN_USER="${MQTT_ADMIN_USER:-linx-admin}"
ADMIN_PASSWORD="${MQTT_ADMIN_PASSWORD:-}"

if [[ "${ENV:-dev}" != "dev" && -z "${ADMIN_PASSWORD}" ]]; then
  echo "ERROR: MQTT_ADMIN_PASSWORD obrigatorio fora de dev" >&2
  exit 1
fi
if [[ -z "${ADMIN_PASSWORD}" ]]; then
  ADMIN_PASSWORD="linx-admin-dev-change-me"
  echo "WARNING: usando senha DEV do admin dynsec — troque MQTT_ADMIN_PASSWORD" >&2
fi

mkdir -p "${DATA_DIR}"

if [[ -f "${STATE_FILE}" ]]; then
  echo "dynamic-security.json já existe em ${STATE_FILE}; nada a fazer"
  exit 0
fi

# `dynsec init` cria o JSON e o usuário admin (com role superuser) lendo a
# senha do stdin. Roda dentro da imagem para não exigir mosquitto_ctrl no host.
printf '%s\n%s\n' "${ADMIN_PASSWORD}" "${ADMIN_PASSWORD}" |
  docker run --rm -i \
    -v "${DATA_DIR}:/mosquitto/data" \
    eclipse-mosquitto:2 \
    sh -eu -c 'mosquitto_ctrl dynsec init /mosquitto/data/dynamic-security.json "$1"' \
    _ "${ADMIN_USER}"

# O broker roda como uid/gid 1883 e precisa ler/gravar o estado.
chown 1883:1883 "${STATE_FILE}" 2>/dev/null || true
chmod 0640 "${STATE_FILE}"
echo "dynamic-security.json criado para o admin ${ADMIN_USER}"
