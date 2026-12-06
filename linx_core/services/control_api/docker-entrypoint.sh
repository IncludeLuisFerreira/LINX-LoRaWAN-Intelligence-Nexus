#! /bin/sh

set -e

echo "Applying control_api migrations..."
max_attempts=30
attempt=1
last_error=""
same_error_count=0
while true; do
    current_error=$(python -m alembic -c /app/services/control_api/alembic.ini upgrade head 2>&1 || true)
    status=$?
    if [ "$status" -eq 0 ]; then
        break
    fi
    # Estado permanente (ex.: version tables ambíguas) não melhora com retry:
    # dois erros idênticos em sequência → falha rápida.
    if [ "$current_error" = "$last_error" ]; then
        same_error_count=$((same_error_count + 1))
    else
        same_error_count=0
        last_error="$current_error"
    fi
    if [ "$same_error_count" -ge 1 ]; then
        echo "ERROR: migration error is permanent (identical on retry). Aborting:" >&2
        echo "$current_error" >&2
        exit 1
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
