import os

# O Settings do provisioner herda `SERVICE_TOKEN` (plano de controle) e lê
# `APP_SERVICE_TOKEN_PEPPER`/`PROVISIONER_SERVICE_TOKEN` do ambiente. Definir
# antes da importação evita que o startup de testes dependa do .env.
os.environ.setdefault("SERVICE_TOKEN", "test-service-token-0123456789abcdef")
os.environ.setdefault(
    "APP_SERVICE_TOKEN_PEPPER", "test-app-pepper-0123456789abcdef"
)
os.environ.setdefault(
    "PROVISIONER_SERVICE_TOKEN", "test-provisioner-token-0123456789abcdef"
)
