# --- STAGE 1: Builder ---
FROM python:3.12.10-slim AS builder

WORKDIR /app

RUN pip install --no-cache-dir poetry==2.4.1

COPY shared ./shared
COPY services/notifications_api ./services/notifications_api

RUN poetry -C services/notifications_api config virtualenvs.in-project true \
    && poetry -C services/notifications_api install --without dev --no-interaction --no-ansi

# --- STAGE 2: Runtime ---
FROM python:3.12.10-slim AS runtime

WORKDIR /app

RUN adduser --disabled-password --gecos "" appuser

COPY --from=builder /app/shared ./shared
COPY --from=builder /app/services/notifications_api ./services/notifications_api

ENV PATH="/app/services/notifications_api/.venv/bin:$PATH" \
    PYTHONPATH=/app/services/notifications_api/src:/app/shared/src

RUN chown -R appuser:appuser /app

USER appuser

EXPOSE 8000

CMD ["uvicorn", "notifications_api.main:app", "--host", "0.0.0.0", "--port", "8000"]
