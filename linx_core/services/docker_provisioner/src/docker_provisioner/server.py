import logging
import secrets
from collections.abc import Iterable
from concurrent import futures
from uuid import UUID

import docker
import grpc
import requests
from linx_shared.grpc import (
    linx_docker_provisioner_pb2,
    linx_docker_provisioner_pb2_grpc,
)
from linx_shared.logging import configure_logging

from docker_provisioner.config import settings
from docker_provisioner.docker_service import (
    PortPoolExhausted,
    ProvisioningError,
    deprovision_application,
    provision_application,
)

logger = logging.getLogger(__name__)

AUTH_METADATA_KEY = "authorization"
BEARER_PREFIX = "Bearer "
MIN_SERVICE_TOKEN_LENGTH = 32
PLACEHOLDER_SERVICE_TOKENS = frozenset(
    {"changeme", "change-me", "change-me-in-production"}
)
_UNAUTHENTICATED_DETAILS = "Not authorized"


def _extract_bearer_token(
    invocation_metadata: Iterable[tuple[str, str]] | None,
) -> str | None:
    """Extrai o token do metadado `authorization: Bearer <token>`."""
    for key, value in invocation_metadata or ():
        if key.lower() == AUTH_METADATA_KEY and value.startswith(
            BEARER_PREFIX
        ):
            prefix_len = len(BEARER_PREFIX)
            return value[prefix_len:].strip()
    return None


def _validate_secret(token: str, name: str) -> None:
    """Rejeita segredo ausente, placeholder ou curto.

    Levanta ``RuntimeError`` com o nome da variável de ambiente para que o
    operador saiba exatamente qual credencial corrigir.
    """
    cleaned = (token or "").strip()
    if not cleaned:
        raise RuntimeError(f"{name} is not configured.")
    if cleaned in PLACEHOLDER_SERVICE_TOKENS:
        raise RuntimeError(
            f"{name} uses a known placeholder value; "
            "set a unique random secret."
        )
    if len(cleaned) < MIN_SERVICE_TOKEN_LENGTH:
        raise RuntimeError(
            f"{name} must be at least "
            f"{MIN_SERVICE_TOKEN_LENGTH} characters long."
        )


def ensure_service_token() -> None:
    """Falha o startup se alguma credencial estiver ausente ou fraca.

    ``app_service_token_pepper`` deriva o ``APP_SERVICE_TOKEN`` injetado em
    cada container; ``provisioner_service_token`` autentica a chamada gRPC do
    identity_api. Eles precisam ser segredos reais e distintos entre si e do
    ``SERVICE_TOKEN`` do plano de controle: um tenant comprometido não pode
    herdar credencial administrativa.
    """
    pepper = (settings.app_service_token_pepper or "").strip()
    provisioner_token = (settings.provisioner_service_token or "").strip()
    control_plane_token = (settings.service_token or "").strip()

    _validate_secret(pepper, "APP_SERVICE_TOKEN_PEPPER")
    _validate_secret(provisioner_token, "PROVISIONER_SERVICE_TOKEN")
    if secrets.compare_digest(
        pepper.encode("utf-8"), provisioner_token.encode("utf-8")
    ):
        raise RuntimeError(
            "APP_SERVICE_TOKEN_PEPPER and PROVISIONER_SERVICE_TOKEN must be "
            "different values."
        )
    if control_plane_token and secrets.compare_digest(
        pepper.encode("utf-8"), control_plane_token.encode("utf-8")
    ):
        raise RuntimeError(
            "APP_SERVICE_TOKEN_PEPPER must differ from the control-plane "
            "SERVICE_TOKEN."
        )


def authorize(context) -> None:
    """Valida o token de serviço nos metadados da chamada gRPC.

    Falha fechada e em tempo constante: qualquer chamada sem o metadado
    correto é recusada como UNAUTHENTICATED, sem vazar o segredo esperado.
    """
    expected = (settings.provisioner_service_token or "").strip()
    if not expected:
        logger.error(
            "PROVISIONER_SERVICE_TOKEN não configurado; "
            "recusando chamada gRPC."
        )
        context.abort(
            grpc.StatusCode.UNAUTHENTICATED, _UNAUTHENTICATED_DETAILS
        )

    provided = _extract_bearer_token(context.invocation_metadata()) or ""
    if not secrets.compare_digest(
        provided.encode("utf-8"), expected.encode("utf-8")
    ):
        context.abort(
            grpc.StatusCode.UNAUTHENTICATED, _UNAUTHENTICATED_DETAILS
        )


class DockerProvisionerServicer(
    linx_docker_provisioner_pb2_grpc.DockerProvisionerServicer
):
    """Implementação gRPC do provisionamento Docker por aplicação."""

    def __init__(self, client_factory=None) -> None:
        # O client é criado sob demanda para que o servidor gRPC suba mesmo
        # quando o Docker ainda não estiver disponível; cada chamada falha
        # com UNAVAILABLE nesse caso.
        self._client_factory = client_factory or docker.from_env

    def ProvisionApplication(self, request, context):
        authorize(context)

        try:
            app_id = str(UUID(request.app_id))
        except ValueError:
            context.abort(
                grpc.StatusCode.INVALID_ARGUMENT,
                f"app_id inválido: {request.app_id}",
            )

        try:
            client = self._client_factory()
            try:
                result = provision_application(
                    client,
                    app_id,
                    image=settings.provision_image,
                    port_min=settings.provision_port_min,
                    port_max=settings.provision_port_max,
                    bind_host=settings.provision_bind_host,
                    network_prefix=settings.provision_network_prefix,
                    container_port=settings.provision_container_port,
                    app_service_token_pepper=settings.app_service_token_pepper,
                    credential_version=getattr(
                        request, "credential_version", 0
                    ),
                    app_service_token=getattr(
                        request, "app_service_token", ""
                    ),
                    rabbit_url=getattr(request, "rabbit_url", ""),
                    mqtt_username=getattr(request, "mqtt_username", ""),
                    mqtt_password=getattr(request, "mqtt_password", ""),
                    previous_app_service_token=getattr(
                        request, "previous_app_service_token", ""
                    ),
                    app_service_token_grace_until=getattr(
                        request, "app_service_token_grace_until", ""
                    ),
                    mem_limit=settings.provision_mem_limit,
                    cpu_limit=settings.provision_cpu_limit,
                    pids_limit=settings.provision_pids_limit,
                    read_only_rootfs=settings.provision_read_only_rootfs,
                    tmpfs_size=settings.provision_tmpfs_size,
                    user=settings.provision_user,
                    network_internal=settings.provision_network_internal,
                    egress_network=settings.provision_egress_network,
                    tenant_plan=getattr(request, "tenant_plan", ""),
                )
            finally:
                # Cada requisição cria um DockerClient; fecha a sessão HTTP
                # subjacente para não deixar conexões acumuladas.
                client.close()
        except PortPoolExhausted as exc:
            context.abort(grpc.StatusCode.RESOURCE_EXHAUSTED, exc.message)
        except ProvisioningError as exc:
            context.abort(exc.status, exc.message)
        except (
            docker.errors.DockerException,
            requests.exceptions.RequestException,
        ):
            logger.exception("Falha ao obter client Docker")
            context.abort(
                grpc.StatusCode.UNAVAILABLE,
                "Docker daemon is unavailable",
            )

        return linx_docker_provisioner_pb2.ProvisionApplicationResponse(
            container_id=result.container_id,
            port=result.port,
            network=result.network,
            image=result.image,
            status=result.status,
            created=result.created,
            mqtt_topic=result.mqtt_topic,
            applied_credential_version=result.applied_credential_version,
            applied_token_fingerprint=result.applied_token_fingerprint,
        )

    def DeprovisionApplication(self, request, context):
        authorize(context)

        try:
            app_id = str(UUID(request.app_id))
        except ValueError:
            context.abort(
                grpc.StatusCode.INVALID_ARGUMENT,
                f"app_id inválido: {request.app_id}",
            )

        try:
            client = self._client_factory()
            try:
                result = deprovision_application(
                    client,
                    app_id,
                    network_prefix=settings.provision_network_prefix,
                )
            finally:
                client.close()
        except ProvisioningError as exc:
            context.abort(exc.status, exc.message)
        except (
            docker.errors.DockerException,
            requests.exceptions.RequestException,
        ):
            logger.exception("Falha ao obter client Docker")
            context.abort(
                grpc.StatusCode.UNAVAILABLE,
                "Docker daemon is unavailable",
            )

        return linx_docker_provisioner_pb2.DeprovisionApplicationResponse(
            network=result.network,
            removed=result.removed,
            containers_removed=result.containers_removed,
        )


def _build_bind_address(host: str, port: int) -> str:
    if ":" in host:
        return f"[{host}]:{port}"
    return f"{host}:{port}"


def _is_production() -> bool:
    return (settings.environment or "").strip().lower() == "production"


def _tls_paths() -> tuple[str, str, str]:
    return (
        (settings.grpc_tls_ca_cert_path or "").strip(),
        (settings.grpc_tls_cert_chain_path or "").strip(),
        (settings.grpc_tls_private_key_path or "").strip(),
    )


def ensure_grpc_transport() -> None:
    """Valida a configuração de transporte antes de fazer bind.

    Produção falha fechada sem mTLS completo e rejeita modo inseguro. Em
    dev/staging, TLS parcial também falha; texto claro só é aceito com
    GRPC_ALLOW_INSECURE=true explícito.
    """
    ca_path, cert_path, key_path = _tls_paths()
    configured = [bool(path) for path in (ca_path, cert_path, key_path)]
    tls_complete = all(configured)
    if _is_production():
        if settings.grpc_allow_insecure:
            raise RuntimeError(
                "GRPC_ALLOW_INSECURE não é permitido em produção."
            )
        if not tls_complete:
            raise RuntimeError(
                "Produção exige mTLS gRPC completo: configure "
                "GRPC_TLS_CA_CERT_PATH, GRPC_TLS_CERT_CHAIN_PATH e "
                "GRPC_TLS_PRIVATE_KEY_PATH."
            )
        return
    if any(configured) and not tls_complete:
        raise RuntimeError(
            "Configuração mTLS parcial: configure juntos "
            "GRPC_TLS_CA_CERT_PATH, GRPC_TLS_CERT_CHAIN_PATH e "
            "GRPC_TLS_PRIVATE_KEY_PATH."
        )
    if not tls_complete and not settings.grpc_allow_insecure:
        raise RuntimeError(
            "mTLS não configurado. Configure os caminhos TLS ou, apenas em "
            "desenvolvimento/testes, GRPC_ALLOW_INSECURE=true."
        )


def _read_tls_file(path: str, label: str) -> bytes:
    try:
        with open(path, "rb") as handle:
            content = handle.read()
    except OSError as err:
        raise RuntimeError(
            f"Não foi possível ler {label} em {path}: {err}"
        ) from err
    if not content:
        raise RuntimeError(f"Arquivo de {label} vazio: {path}")
    return content


def _build_server_credentials(
    ca_path: str, cert_path: str, key_path: str
) -> grpc.ServerCredentials:
    return grpc.ssl_server_credentials(
        [
            (
                _read_tls_file(key_path, "chave privada"),
                _read_tls_file(cert_path, "certificado"),
            )
        ],
        root_certificates=_read_tls_file(ca_path, "CA"),
        require_client_auth=True,
    )


def create_server(
    servicer: DockerProvisionerServicer | None = None,
) -> grpc.Server:
    """Cria o servidor gRPC com mTLS (ou inseguro só em dev explícito)."""
    ensure_grpc_transport()
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=10))
    if servicer is None:
        servicer = DockerProvisionerServicer()
    linx_docker_provisioner_pb2_grpc.add_DockerProvisionerServicer_to_server(
        servicer, server
    )

    bind_address = _build_bind_address(settings.grpc_host, settings.grpc_port)
    ca_path, cert_path, key_path = _tls_paths()
    if all((ca_path, cert_path, key_path)):
        credentials = _build_server_credentials(ca_path, cert_path, key_path)
        port = server.add_secure_port(bind_address, credentials)
        if port == 0:
            raise RuntimeError(
                "Não foi possível fazer bind mTLS do servidor gRPC em "
                f"{bind_address}"
            )
        logger.info("Servindo gRPC com mTLS em %s", bind_address)
        # Fase 1 do rollout: porta legada opcional em texto claro, somente
        # fora de produção e com opt-in explícito.
        insecure_port = settings.grpc_insecure_port
        if settings.grpc_allow_insecure and insecure_port:
            if insecure_port == settings.grpc_port:
                raise RuntimeError(
                    "GRPC_INSECURE_PORT deve ser diferente de GRPC_PORT."
                )
            legacy_address = _build_bind_address(
                settings.grpc_host, insecure_port
            )
            legacy_bound = server.add_insecure_port(legacy_address)
            if legacy_bound == 0:
                raise RuntimeError(
                    "Não foi possível fazer bind legado em "
                    f"{legacy_address}"
                )
            logger.warning(
                "Porta gRPC legada sem TLS habilitada em %s "
                "(GRPC_ALLOW_INSECURE=true, apenas rollout dev/staging).",
                legacy_address,
            )
        return server

    port = server.add_insecure_port(bind_address)
    if port == 0:
        raise RuntimeError(
            f"Não foi possível fazer bind do servidor gRPC em "
            f"{bind_address}"
        )
    logger.warning(
        "Servindo gRPC em modo inseguro em %s (ALLOW_INSECURE apenas "
        "dev/testes).",
        bind_address,
    )
    return server


def serve() -> None:
    """Valida o token, inicia o servidor e aguarda terminação."""
    configure_logging("docker-provisioner", fallback_to_text=True)
    ensure_service_token()
    server = create_server()
    server.start()
    server.wait_for_termination()


if __name__ == "__main__":
    serve()
