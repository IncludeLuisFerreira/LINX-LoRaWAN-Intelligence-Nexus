# --- STAGE 1: Builder ---
FROM python:3.12.10-slim AS builder

WORKDIR /app

RUN pip install --no-cache-dir poetry==2.4.1

COPY shared ./shared
COPY services/integration_edge ./services/integration_edge

RUN poetry -C services/integration_edge config virtualenvs.in-project true \
    && poetry -C services/integration_edge install --without dev --no-interaction --no-ansi

# --- STAGE 2: Runtime ---
FROM python:3.12.10-slim AS runtime

WORKDIR /app

RUN adduser --disabled-password --gecos "" appuser

COPY --from=builder /app/shared ./shared
COPY --from=builder /app/services/integration_edge ./services/integration_edge

ENV PATH="/app/services/integration_edge/.venv/bin:$PATH" \
    PYTHONPATH=/app/services/integration_edge/src:/app/shared/src \
    PYTHONUNBUFFERED=1

RUN chown -R appuser:appuser /app

USER appuser

EXPOSE 8000

CMD ["uvicorn", "integration_edge.main:app", "--host", "0.0.0.0", "--port", "8000"]
