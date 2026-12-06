# --- STAGE 1: Builder ---
FROM python:3.12-slim AS builder

WORKDIR /app

RUN pip install --no-cache-dir poetry==2.4.1

COPY client/services/telemetry_consumer ./client/services/telemetry_consumer
COPY linx_core/shared ./linx_core/shared

RUN poetry -C client/services/telemetry_consumer config virtualenvs.in-project true \
    && poetry -C client/services/telemetry_consumer install --without dev --no-interaction --no-ansi

# --- STAGE 2: Runtime ---
FROM python:3.12-slim AS runtime

WORKDIR /app

RUN adduser --disabled-password --gecos "" appuser

COPY --from=builder /app/client/services/telemetry_consumer/.venv ./client/services/telemetry_consumer/.venv
COPY --from=builder /app/client/services/telemetry_consumer/src ./client/services/telemetry_consumer/src
COPY --from=builder /app/client/services/telemetry_consumer/pyproject.toml ./client/services/telemetry_consumer/pyproject.toml
COPY --from=builder /app/client/services/telemetry_consumer/poetry.lock ./client/services/telemetry_consumer/poetry.lock
COPY --from=builder /app/linx_core/shared/src ./linx_core/shared/src
COPY --from=builder /app/linx_core/shared/pyproject.toml ./linx_core/shared/pyproject.toml

ENV PATH="/app/client/services/telemetry_consumer/.venv/bin:$PATH" \
    PYTHONPATH=/app/client/services/telemetry_consumer/src:/app/linx_core/shared/src

RUN chown -R appuser:appuser /app

USER appuser

EXPOSE 8000

CMD ["python", "-m", "uvicorn", "telemetry_consumer.app:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
