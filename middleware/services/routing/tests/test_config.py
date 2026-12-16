import pytest
from pydantic import ValidationError

from routing.config import RoutingSettings

_VALID_RABBIT_URL = "amqp://linx:secret-rabbit-pass@localhost:5672/%2f"


def test_settings_defaults(monkeypatch):
    for var in (
        "MQTT_BROKER_HOST",
        "MQTT_BROKER_PORT",
        "MQTT_TLS_ENABLED",
        "MQTT_CA_CERT",
        "MQTT_TOPIC",
        "MQTT_QOS",
        "MQTT_CLIENT_ID",
        "MQTT_USERNAME",
        "MQTT_PASSWORD",
        "MQTT_CONNECT_MAX_ATTEMPTS",
        "MQTT_CONNECT_BACKOFF_SECONDS",
        "RABBIT_EXCHANGE_PREFIX",
        "RABBIT_AUDIT_QUEUE",
        "MAX_PAYLOAD_BYTES",
        "RABBIT_CONNECT_MAX_ATTEMPTS",
        "RABBIT_CONNECT_BACKOFF_SECONDS",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("RABBIT_URL", _VALID_RABBIT_URL)

    settings = RoutingSettings(_env_file=None)

    assert settings.mqtt_broker_host == "localhost"
    assert settings.mqtt_broker_port == 8883
    assert settings.mqtt_tls_enabled is True
    assert settings.mqtt_ca_cert == ""
    assert settings.mqtt_topic == "application/+/device/+/event/up"
    assert settings.mqtt_qos == 1
    assert settings.mqtt_client_id == "linx-routing"
    assert settings.mqtt_username == ""
    assert settings.mqtt_password == ""
    assert settings.mqtt_connect_max_attempts == 5
    assert settings.mqtt_connect_backoff_seconds == 1.0
    assert settings.rabbit_url == _VALID_RABBIT_URL
    assert settings.rabbit_exchange_prefix == "linx.telemetry"
    assert settings.rabbit_audit_queue == "linx.telemetry.audit"
    assert settings.max_payload_bytes == 65536
    assert settings.rabbit_connect_max_attempts == 5
    assert settings.rabbit_connect_backoff_seconds == 1.0
    assert "rabbit_central_queue" not in RoutingSettings.model_fields


def test_settings_override(monkeypatch):
    for var in (
        "MQTT_TOPIC",
        "MAX_PAYLOAD_BYTES",
        "RABBIT_CONNECT_MAX_ATTEMPTS",
        "RABBIT_CONNECT_BACKOFF_SECONDS",
    ):
        monkeypatch.delenv(var, raising=False)

    monkeypatch.setenv("MQTT_BROKER_HOST", "broker.example.com")
    monkeypatch.setenv("MQTT_BROKER_PORT", "8884")
    monkeypatch.setenv("MQTT_TLS_ENABLED", "false")
    monkeypatch.setenv("MQTT_CA_CERT", "/certs/ca.crt")
    monkeypatch.setenv("MQTT_QOS", "0")
    monkeypatch.setenv("MQTT_CLIENT_ID", "custom-client")
    monkeypatch.setenv("MQTT_USERNAME", "routing")
    monkeypatch.setenv("MQTT_PASSWORD", "s3gredo")
    monkeypatch.setenv("RABBIT_URL", "amqp://linx:secret@rabbitmq:5672/%2f")
    monkeypatch.setenv("RABBIT_EXCHANGE_PREFIX", "custom.telemetry")
    monkeypatch.setenv("RABBIT_AUDIT_QUEUE", "custom.audit")
    monkeypatch.setenv("MAX_PAYLOAD_BYTES", "1024")

    settings = RoutingSettings(_env_file=None)

    assert settings.mqtt_broker_host == "broker.example.com"
    assert settings.mqtt_broker_port == 8884
    assert settings.mqtt_tls_enabled is False
    assert settings.mqtt_ca_cert == "/certs/ca.crt"
    assert settings.mqtt_qos == 0
    assert settings.mqtt_client_id == "custom-client"
    assert settings.mqtt_username == "routing"
    assert settings.mqtt_password == "s3gredo"
    assert settings.rabbit_url == "amqp://linx:secret@rabbitmq:5672/%2f"
    assert settings.rabbit_exchange_prefix == "custom.telemetry"
    assert settings.rabbit_audit_queue == "custom.audit"
    assert settings.max_payload_bytes == 1024


def test_startup_rejects_missing_rabbit_url(monkeypatch):
    monkeypatch.delenv("RABBIT_URL", raising=False)
    with pytest.raises(ValidationError, match="RABBIT_URL"):
        RoutingSettings(_env_file=None)


def test_startup_rejects_guest_credentials(monkeypatch):
    monkeypatch.setenv("RABBIT_URL", "amqp://guest:guest@localhost:5672/%2f")
    with pytest.raises(ValidationError, match="insecure default"):
        RoutingSettings(_env_file=None)


def test_startup_accepts_real_rabbit_url(monkeypatch):
    monkeypatch.setenv("RABBIT_URL", _VALID_RABBIT_URL)
    settings = RoutingSettings(_env_file=None)
    assert settings.rabbit_url == _VALID_RABBIT_URL
