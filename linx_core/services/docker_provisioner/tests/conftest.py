import os

# O Settings do provisioner herda `SERVICE_TOKEN` (plano de controle) e lê
# `TENANT_SERVICE_TOKEN`/`PROVISIONER_SERVICE_TOKEN` do ambiente. Definir antes
# da importação evita que o startup de testes dependa do .env.
os.environ.setdefault("SERVICE_TOKEN", "test-service-token-0123456789abcdef")
os.environ.setdefault(
    "TENANT_SERVICE_TOKEN", "test-tenant-token-0123456789abcdef"
)
os.environ.setdefault(
    "PROVISIONER_SERVICE_TOKEN", "test-provisioner-token-0123456789abcdef"
)
