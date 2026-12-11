from linx_shared.core.mqtt import (
    derive_mqtt_tenant_password,
    mqtt_tenant_publish_topic,
    mqtt_tenant_role,
    mqtt_tenant_subscribe_topic,
    mqtt_tenant_user,
)
from linx_shared.core.rabbitmq import derive_tenant_password


def test_mqtt_tenant_user_prefixes_app_id():
    assert mqtt_tenant_user("abc123") == "linx_tenant.abc123"


def test_mqtt_tenant_role_is_distinct_from_user():
    assert mqtt_tenant_role("abc123") == "tenant-abc123"


def test_mqtt_tenant_topics_are_scoped_to_application():
    assert mqtt_tenant_subscribe_topic("abc123") == "application/abc123/#"
    assert mqtt_tenant_publish_topic("abc123") == "application/abc123/device/#"


def test_derive_mqtt_tenant_password_is_deterministic_and_secret_bound():
    first = derive_mqtt_tenant_password("app-1", "secret")
    assert first == derive_mqtt_tenant_password("app-1", "secret")
    assert first != derive_mqtt_tenant_password("app-1", "other")
    assert first != derive_mqtt_tenant_password("app-2", "secret")


def test_derive_mqtt_password_uses_separate_domain_from_rabbitmq():
    app_id = "app-1"
    assert derive_mqtt_tenant_password(app_id, "secret") != (
        derive_tenant_password(app_id, "secret")
    )
