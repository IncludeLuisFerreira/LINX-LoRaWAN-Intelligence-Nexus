#!/usr/bin/env sh
# Garante a separação de credenciais no nginx do dashboard:
# - /api/ usa o access JWT do browser (Authorization: Bearer);
# - /ws/ continua recebendo X-Service-Token (browser não envia headers em WS).
set -eu

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
NGINX_CONF="$SCRIPT_DIR/../nginx.conf"

if [ ! -f "$NGINX_CONF" ]; then
    echo "FALHA: $NGINX_CONF não encontrado." >&2
    exit 1
fi

api_block="$(awk '/location \^~ \/api\//,/^    }/' "$NGINX_CONF")"
if printf '%s\n' "$api_block" | grep -q 'proxy_set_header X-Service-Token'; then
    echo "FALHA: /api injeta X-Service-Token; o browser deve usar Bearer JWT." >&2
    exit 1
fi

ws_block="$(awk '/location \/ws\//,/^    }/' "$NGINX_CONF")"
if ! printf '%s\n' "$ws_block" | grep -q 'proxy_set_header X-Service-Token'; then
    echo "FALHA: /ws deve continuar injetando X-Service-Token." >&2
    exit 1
fi

echo "OK: /api usa Bearer JWT; /ws mantém X-Service-Token."
