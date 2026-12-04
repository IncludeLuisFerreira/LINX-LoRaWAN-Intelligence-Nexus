#! /bin/sh

set -e

echo "Starting uvicorn..."
exec python -m uvicorn controle_api.main:app --host 0.0.0.0 --port 8000
