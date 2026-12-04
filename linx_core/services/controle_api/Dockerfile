# --- STAGE 1: Builder ---
FROM python:3.12.10-slim AS builder

WORKDIR /app

RUN pip install --no-cache-dir poetry==2.4.1

COPY shared ./shared
COPY services/controle_api ./services/controle_api

RUN poetry -C services/controle_api config virtualenvs.in-project true \
    && poetry -C services/controle_api install --without dev --no-interaction --no-ansi

# --- STAGE 2: Runtime ---
FROM python:3.12.10-slim AS runtime

WORKDIR /app

RUN adduser --disabled-password --gecos "" appuser

COPY --from=builder /app/shared ./shared
COPY --from=builder /app/services/controle_api ./services/controle_api

ENV PATH="/app/services/controle_api/.venv/bin:$PATH" \
    PYTHONPATH=/app/services/controle_api/src:/app/shared/src

RUN chmod +x ./services/controle_api/docker-entrypoint.sh \
    && chown -R appuser:appuser /app

USER appuser

EXPOSE 8000

ENTRYPOINT [ "./services/controle_api/docker-entrypoint.sh" ]
