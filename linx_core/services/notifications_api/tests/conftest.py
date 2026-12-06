import os

# O singleton de config é construído no import; testes que importam o pacote
# precisam de um token válido antes disso.
os.environ.setdefault(
    "NOTIFICATIONS_SERVICE_TOKEN", "test-notifications-token-0123456789abcdef"
)
