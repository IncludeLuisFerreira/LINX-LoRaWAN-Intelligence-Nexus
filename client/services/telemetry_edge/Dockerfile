# --- STAGE 1: Builder ---
FROM python:3.12-slim AS builder

WORKDIR /app

RUN pip install --no-cache-dir poetry==2.4.1

COPY client/services/telemetry_edge ./client/services/telemetry_edge
COPY linx_core/shared ./linx_core/shared

RUN poetry -C client/services/telemetry_edge config virtualenvs.in-project true \
    && poetry -C client/services/telemetry_edge install --without dev --no-interaction --no-ansi

# --- STAGE 2: Runtime ---
FROM python:3.12-slim AS runtime

WORKDIR /app

RUN adduser --disabled-password --gecos "" appuser

COPY --from=builder /app/client/services/telemetry_edge/.venv ./client/services/telemetry_edge/.venv
COPY --from=builder /app/client/services/telemetry_edge/src ./client/services/telemetry_edge/src
COPY --from=builder /app/client/services/telemetry_edge/pyproject.toml ./client/services/telemetry_edge/pyproject.toml
COPY --from=builder /app/client/services/telemetry_edge/poetry.lock ./client/services/telemetry_edge/poetry.lock
COPY --from=builder /app/linx_core/shared/src ./linx_core/shared/src
COPY --from=builder /app/linx_core/shared/pyproject.toml ./linx_core/shared/pyproject.toml

ENV PATH="/app/client/services/telemetry_edge/.venv/bin:$PATH" \
    PYTHONPATH=/app/client/services/telemetry_edge/src:/app/linx_core/shared/src

RUN chown -R appuser:appuser /app

USER appuser

EXPOSE 8000

CMD ["python", "-m", "uvicorn", "telemetry_edge.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
