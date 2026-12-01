#!/usr/bin/env sh
# Garante a separação de credenciais no nginx do dashboard:
# - /api/ usa o access JWT do browser (Authorization: Bearer);
# - /ws/ usa ticket efêmero (?ticket=) validado pelo telemetry_consumer;
# - nenhum dos dois injeta X-Service-Token.
set -eu

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
NGINX_CONF="$SCRIPT_DIR/../nginx.conf"

if [ ! -f "$NGINX_CONF" ]; then
    echo "FALHA: $NGINX_CONF não encontrado." >&2
    exit 1
fi

api_block="$(awk '/location \^~ \/api\//,/^    }/' "$NGINX_CONF")"
if [ -z "$api_block" ]; then
    echo "FALHA: bloco location /api não encontrado no nginx.conf." >&2
    exit 1
fi
if printf '%s\n' "$api_block" | grep -q 'proxy_set_header X-Service-Token'; then
    echo "FALHA: /api injeta X-Service-Token; use Bearer JWT." >&2
    exit 1
fi

ws_block="$(awk '/location \/ws\//,/^    }/' "$NGINX_CONF")"
if [ -z "$ws_block" ]; then
    echo "FALHA: bloco location /ws não encontrado no nginx.conf." >&2
    exit 1
fi
if printf '%s\n' "$ws_block" | grep -q 'proxy_set_header X-Service-Token'; then
    echo "FALHA: /ws injeta X-Service-Token; use ticket efêmero." >&2
    exit 1
fi
if ! printf '%s\n' "$ws_block" | grep -q 'proxy_set_header Upgrade'; then
    echo "FALHA: /ws não encaminha o header Upgrade do WebSocket." >&2
    exit 1
fi
if ! printf '%s\n' "$ws_block" | grep -q 'access_log off;'; then
    echo "FALHA: /ws registra o ticket (?ticket=) no access log." >&2
    exit 1
fi

echo "OK: /api usa Bearer JWT; /ws usa ticket sem log; nenhum injeta token de serviço."
