#! /bin/sh

set -e

echo "Applying controle_api migrations..."
max_attempts=30
attempt=1
until python -m alembic -c /app/services/controle_api/alembic.ini upgrade head; do
    if [ "$attempt" -ge "$max_attempts" ]; then
        echo "ERROR: migrations failed after ${max_attempts} attempts. Aborting." >&2
        exit 1
    fi
    echo "Migration failed (tables not ready?). Retrying in 3s... (${attempt}/${max_attempts})"
    attempt=$((attempt + 1))
    sleep 3
done

echo "Starting uvicorn..."
exec python -m uvicorn controle_api.main:app --host 0.0.0.0 --port 8000
