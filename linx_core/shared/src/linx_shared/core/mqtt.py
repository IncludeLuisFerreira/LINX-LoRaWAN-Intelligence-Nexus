"""Identidade e autorização MQTT por tenant (Mosquitto Dynamic Security).

O isolamento MQTT é feito pelo plugin de Dynamic Security do Mosquitto: cada
aplicação recebe um client ``linx_tenant.{app_id}`` com um role cujas ACLs
cobrem apenas ``application/{app_id}/...``. A senha é derivada
(HMAC-SHA256) do ``app_id`` com ``MOSQUITTO_TENANT_SECRET``, sem armazenar
segredo no banco de controle — mesmo padrão do RabbitMQ.
"""

from linx_shared.core.rabbitmq import derive_tenant_password

MQTT_TENANT_USER_PREFIX = "linx_tenant"
MQTT_TENANT_ROLE_PREFIX = "tenant"


def mqtt_tenant_user(app_id: str) -> str:
    """Nome do client Mosquitto do tenant."""
    return f"{MQTT_TENANT_USER_PREFIX}.{app_id}"


def mqtt_tenant_role(app_id: str) -> str:
    """Nome do role Dynamic Security do tenant."""
    return f"{MQTT_TENANT_ROLE_PREFIX}-{app_id}"


def mqtt_tenant_subscribe_topic(app_id: str) -> str:
    """Filtro de assinatura restrito à árvore da aplicação."""
    return f"application/{app_id}/#"


def mqtt_tenant_publish_topic(app_id: str) -> str:
    """Filtro de publicação restrito aos dispositivos da aplicação."""
    return f"application/{app_id}/device/#"


def derive_mqtt_tenant_password(app_id: str, secret: str) -> str:
    """Senha determinística do client MQTT do tenant."""
    return derive_tenant_password(app_id, secret)
