#! /bin/sh

set -e

echo "Applying control_api migrations..."
max_attempts=30
attempt=1
while true; do
    # `|| true` mascararia o status: o assignment terminaria sempre com 0 e o
    # entrypoint subiria o uvicorn mesmo com migration falhada.
    set +e
    current_error=$(python -m alembic -c /app/services/control_api/alembic.ini upgrade head 2>&1)
    status=$?
    set -e
    if [ "$status" -eq 0 ]; then
        break
    fi
    if [ "$attempt" -ge "$max_attempts" ]; then
        echo "ERROR: migrations failed after ${max_attempts} attempts. Aborting:" >&2
        echo "$current_error" >&2
        exit 1
    fi
    echo "Migration failed (tables not ready?). Retrying in 3s... (${attempt}/${max_attempts})"
    attempt=$((attempt + 1))
    sleep 3
done

echo "Starting uvicorn..."
exec python -m uvicorn control_api.main:app --host 0.0.0.0 --port 8000
