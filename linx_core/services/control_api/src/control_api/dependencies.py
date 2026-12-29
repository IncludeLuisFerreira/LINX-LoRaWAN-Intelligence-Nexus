from collections.abc import Iterator
from functools import lru_cache
from threading import Lock

from linx_shared.clients.docker_provisioner import DockerProvisionerClient
from linx_shared.messaging.pika_adapter import PikaPublisher
from linx_shared.messaging.publisher import CanonicalEventPublisher

from control_api.chirpstack import ChirpStackClient
from control_api.config import settings
from control_api.mqtt_admin import MqttAdminClient
from control_api.observability.cloudwatch import (
    CloudWatchMetricsReader,
    MetricsReader,
)
from control_api.rabbitmq_client import RabbitMQClient
from control_api.sync import RuleSyncService

_chirpstack_client_lock = Lock()


@lru_cache
def _build_rule_sync_service() -> RuleSyncService:
    return RuleSyncService()


def get_rule_sync_service() -> RuleSyncService:
    return _build_rule_sync_service()


@lru_cache
def _build_chirpstack_client() -> ChirpStackClient:
    return ChirpStackClient(
        settings.chirpstack_host,
        settings.chirpstack_api_token,
        use_tls=settings.chirpstack_use_tls,
        ca_cert=settings.chirpstack_ca_cert,
    )


def get_chirpstack_client() -> ChirpStackClient:
    if _build_chirpstack_client.cache_info().currsize:
        return _build_chirpstack_client()
    with _chirpstack_client_lock:
        return _build_chirpstack_client()


def close_chirpstack_client() -> None:
    with _chirpstack_client_lock:
        if _build_chirpstack_client.cache_info().currsize:
            _build_chirpstack_client().close()
            _build_chirpstack_client.cache_clear()


@lru_cache
def _build_canonical_publisher() -> CanonicalEventPublisher | None:
    if not (settings.rabbitmq_amqp_url or "").strip():
        return None
    return CanonicalEventPublisher(PikaPublisher(settings.rabbitmq_amqp_url))


def get_canonical_publisher() -> CanonicalEventPublisher | None:
    return _build_canonical_publisher()


def close_canonical_publisher() -> None:
    if _build_canonical_publisher.cache_info().currsize:
        publisher = _build_canonical_publisher()
        if publisher is not None:
            publisher.close()
        _build_canonical_publisher.cache_clear()


@lru_cache
def _build_rabbitmq_client() -> RabbitMQClient:
    return RabbitMQClient(
        settings.rabbitmq_management_url,
        settings.rabbitmq_admin_user,
        settings.rabbitmq_admin_password,
        vhost=settings.rabbitmq_vhost,
    )


def get_rabbitmq_client() -> RabbitMQClient:
    return _build_rabbitmq_client()


@lru_cache
def _build_cloudwatch_reader() -> CloudWatchMetricsReader:
    return CloudWatchMetricsReader(
        region=settings.aws_region,
        endpoint_url=settings.cloudwatch_endpoint_url,
    )


def get_cloudwatch_reader() -> MetricsReader:
    return _build_cloudwatch_reader()


@lru_cache
def _build_mqtt_admin_client() -> MqttAdminClient | None:
    if not settings.mosquitto_admin_host:
        return None
    return MqttAdminClient(
        settings.mosquitto_admin_host,
        settings.mosquitto_admin_port,
        settings.mosquitto_admin_username,
        settings.mosquitto_admin_password,
        use_tls=settings.mosquitto_admin_use_tls,
        ca_cert=settings.mosquitto_admin_ca_cert,
        timeout=settings.mosquitto_admin_timeout_seconds,
    )


def get_mqtt_admin_client() -> MqttAdminClient | None:
    return _build_mqtt_admin_client()


def get_docker_provisioner_client() -> (
    Iterator[DockerProvisionerClient | None]
):
    if not settings.provisioner_grpc_host:
        yield None
        return

    client = DockerProvisionerClient(
        target=settings.provisioner_grpc_host,
        provisioner_service_token=settings.provisioner_service_token,
        timeout=settings.provisioner_grpc_timeout_seconds,
        ca_cert_path=settings.provisioner_grpc_ca_cert_path,
        client_cert_path=settings.provisioner_grpc_client_cert_path,
        client_key_path=settings.provisioner_grpc_client_key_path,
        allow_insecure=settings.provisioner_grpc_allow_insecure,
        environment=settings.environment,
    )
    try:
        yield client
    finally:
        client.close()
