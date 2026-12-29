"""Derivação de credenciais e nomes RabbitMQ por tenant.

O namespace de cada aplicação é `linx.telemetry.{app_id}`. A senha do
usuário RabbitMQ é determinística (HMAC-SHA256 do `app_id` com o segredo
do servidor), sem armazenamento de segredo no banco de controle.

A versão 1 do vetor de derivação é imutável (compatibilidade com credenciais
legadas). Versões >= 2 usam um domínio explícito `v{N}:rabbitmq:{app_id}`.
O username legado `tenant.{app_id}` corresponde à versão 1; versões >= 2 usam
`tenant.{app_id}.v{N}`.
"""

import base64
import hashlib
import hmac
import re
from urllib.parse import quote

PASSWORD_LENGTH = 40
NAMESPACE_PREFIX = "linx.telemetry"
CREDENTIAL_TYPE = "rabbitmq"


def tenant_user(app_id: str) -> str:
    """Nome legado do usuário RabbitMQ do tenant (versão 1)."""
    return f"tenant.{app_id}"


def tenant_user_version(app_id: str, version: int = 1) -> str:
    """Username versionado do tenant; v1 mantém o username legado."""
    if version <= 1:
        return tenant_user(app_id)
    return f"tenant.{app_id}.v{version}"


def tenant_namespace_regex(app_id: str) -> str:
    """Regex de permissão casando apenas o namespace da aplicação.

    Casa `linx.telemetry.{app_id}` e qualquer recurso aninhado
    (`linx.telemetry.{app_id}.dlq`), sem casar outros tenants.
    """
    escaped = re.escape(app_id)
    return rf"^{re.escape(NAMESPACE_PREFIX)}\.{escaped}(\.|$)"


def derive_tenant_password(app_id: str, secret: str, version: int = 1) -> str:
    """Senha determinística do tenant (URL-safe, sem armazenamento)."""
    if version < 0:
        raise ValueError("credential version must be non-negative")
    if version <= 1:
        message = app_id
    else:
        message = f"v{version}:{CREDENTIAL_TYPE}:{app_id}"
    digest = hmac.new(
        secret.encode(), message.encode(), hashlib.sha256
    ).digest()
    encoded = base64.urlsafe_b64encode(digest).decode().rstrip("=")
    return encoded[:PASSWORD_LENGTH]


def build_tenant_rabbit_url(
    app_id: str,
    secret: str,
    host: str,
    vhost: str = "/",
    version: int = 1,
) -> str:
    """URL AMQP do tenant com a credencial derivada."""
    password = derive_tenant_password(app_id, secret, version=version)
    user = tenant_user_version(app_id, version)
    encoded_vhost = quote(vhost, safe="")
    return f"amqp://{user}:{password}@{host}/{encoded_vhost}"
