"""Identidade e autorização MQTT por tenant (Mosquitto Dynamic Security).

O isolamento MQTT é feito pelo plugin de Dynamic Security do Mosquitto: cada
aplicação recebe um client ``linx_tenant.{app_id}`` (v1 legado) ou
``linx_tenant.{app_id}.v{N}`` com um role cujas ACLs cobrem apenas
``application/{app_id}/...``. A senha é derivada (HMAC-SHA256) do ``app_id``
com ``MOSQUITTO_TENANT_SECRET``, sem armazenar segredo no banco de controle —
mesmo padrão do RabbitMQ, mas com domínio de derivação próprio (``mqtt:``)
para não gerar a mesma senha nos dois brokers.
"""

import base64
import hashlib
import hmac

MQTT_TENANT_USER_PREFIX = "linx_tenant"
MQTT_TENANT_ROLE_PREFIX = "tenant"
MQTT_PASSWORD_DOMAIN = "mqtt"
PASSWORD_LENGTH = 40
CREDENTIAL_TYPE = "mqtt"


def mqtt_tenant_user(app_id: str) -> str:
    """Nome legado do client Mosquitto do tenant (versão 1)."""
    return f"{MQTT_TENANT_USER_PREFIX}.{app_id}"


def mqtt_tenant_role(app_id: str) -> str:
    """Nome legado do role Dynamic Security do tenant (versão 1)."""
    return f"{MQTT_TENANT_ROLE_PREFIX}-{app_id}"


def mqtt_tenant_user_version(app_id: str, version: int = 1) -> str:
    if version <= 1:
        return mqtt_tenant_user(app_id)
    return f"{MQTT_TENANT_USER_PREFIX}.{app_id}.v{version}"


def mqtt_tenant_role_version(app_id: str, version: int = 1) -> str:
    if version <= 1:
        return mqtt_tenant_role(app_id)
    return f"{MQTT_TENANT_ROLE_PREFIX}-{app_id}.v{version}"


def mqtt_tenant_subscribe_topic(app_id: str) -> str:
    """Filtro de assinatura restrito à árvore da aplicação."""
    return f"application/{app_id}/#"


def mqtt_tenant_publish_topic(app_id: str) -> str:
    """Filtro de publicação restrito aos dispositivos da aplicação."""
    return f"application/{app_id}/device/#"


def derive_mqtt_tenant_password(
    app_id: str, secret: str, version: int = 1
) -> str:
    """Senha determinística do client MQTT do tenant.

    Versão 1 congela o domínio legado ``mqtt:{app_id}``. Versões >= 2 usam
    ``v{N}:mqtt:{app_id}``. Ambas mantêm o corte de 40 chars.
    """
    if version < 0:
        raise ValueError("credential version must be non-negative")
    if version <= 1:
        message = f"{MQTT_PASSWORD_DOMAIN}:{app_id}"
    else:
        message = f"v{version}:{CREDENTIAL_TYPE}:{app_id}"
    digest = hmac.new(
        secret.encode(), message.encode(), hashlib.sha256
    ).digest()
    encoded = base64.urlsafe_b64encode(digest).decode().rstrip("=")
    return encoded[:PASSWORD_LENGTH]
