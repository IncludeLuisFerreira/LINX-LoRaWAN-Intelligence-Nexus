#!/usr/bin/env sh
# Guarda de CI: proíbe VITE_ENABLE_MOCKS truthy em arquivos de deploy.
# A lógica (parsing, comentários, truthy) fica em Python para ser testável.
set -eu

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
exec python3 "$ROOT/scripts/check_mocks_disabled.py" --root "$ROOT"
