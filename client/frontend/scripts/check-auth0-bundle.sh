#!/usr/bin/env sh
# Smoke check do bundle: garante que o build do Vite recebeu a configuração
# Auth0 (issue #370). Vite inlineia import.meta.env em build time; se os ARG
# chegarem vazios, a SPA publicada exibe "Auth0 não configurado".
#
# Uso: scripts/check-auth0-bundle.sh [dist]
#   REQUIRE_AUTH0_CONFIG=true  -> falha quando faltar alguma variável
#   (default false)            -> só valida as variáveis preenchidas
set -eu

DIST="${1:-dist}"
REQUIRE="${REQUIRE_AUTH0_CONFIG:-false}"

if [ ! -d "$DIST" ]; then
    echo "FALHA: diretório de build '$DIST' não encontrado." >&2
    exit 1
fi

for var in VITE_AUTH0_DOMAIN VITE_AUTH0_CLIENT_ID VITE_AUTH0_AUDIENCE; do
    eval "value=\${$var:-}"
    if [ -z "$value" ]; then
        if [ "$REQUIRE" = "true" ]; then
            echo "FALHA: $var vazio no build (REQUIRE_AUTH0_CONFIG=true)." >&2
            exit 1
        fi
        continue
    fi
    if ! grep -R -q -a -- "$value" "$DIST"; then
        echo "FALHA: $var não foi inlineado no bundle ($DIST)." >&2
        exit 1
    fi
done

echo "OK: bundle do frontend contém a configuração Auth0 esperada."
