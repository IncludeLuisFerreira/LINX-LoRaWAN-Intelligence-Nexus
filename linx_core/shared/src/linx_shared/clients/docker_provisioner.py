from __future__ import annotations

from dataclasses import dataclass

import grpc

from linx_shared.grpc import (
    linx_docker_provisioner_pb2,
    linx_docker_provisioner_pb2_grpc,
)

# Tradução dos status gRPC do provisioner para o contrato HTTP do endpoint.
# Códigos de configuração interna (auth/contrato) viram 502 para não expor
# detalhes do serviço; indisponibilidade e esgotamento viram 503.
_GRPC_TO_HTTP_STATUS = {
    grpc.StatusCode.UNAVAILABLE: 503,
    grpc.StatusCode.DEADLINE_EXCEEDED: 504,
    grpc.StatusCode.RESOURCE_EXHAUSTED: 503,
    grpc.StatusCode.ABORTED: 409,
    grpc.StatusCode.UNAUTHENTICATED: 502,
    grpc.StatusCode.PERMISSION_DENIED: 502,
    grpc.StatusCode.INVALID_ARGUMENT: 502,
    grpc.StatusCode.FAILED_PRECONDITION: 502,
    grpc.StatusCode.INTERNAL: 502,
    grpc.StatusCode.UNKNOWN: 502,
}
_DEFAULT_HTTP_STATUS = 502


class ProvisionerClientError(RuntimeError):
    """Falha ao chamar o docker_provisioner, já traduzida para HTTP."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 502,
        grpc_code: grpc.StatusCode | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.grpc_code = grpc_code


@dataclass(frozen=True)
class ProvisionedApplication:
    """Dados públicos devolvidos pelo serviço de provisionamento."""

    container_id: str
    port: int
    network: str
    image: str
    status: str
    created: bool
    mqtt_topic: str
    applied_credential_version: int = 0
    applied_token_fingerprint: str = ""


@dataclass(frozen=True)
class DeprovisionedApplication:
    """Dados públicos devolvidos pela remoção de uma aplicação."""

    network: str
    removed: bool
    containers_removed: int


class DockerProvisionerClient:
    """Cliente gRPC compartilhado para provisionar containers."""

    def __init__(
        self,
        *,
        target: str,
        provisioner_service_token: str,
        timeout: float,
        ca_cert_path: str = "",
        client_cert_path: str = "",
        client_key_path: str = "",
        allow_insecure: bool = False,
        environment: str = "development",
    ) -> None:
        self._target = target
        self._provisioner_service_token = provisioner_service_token
        self._timeout = timeout
        self._ca_cert_path = (ca_cert_path or "").strip()
        self._client_cert_path = (client_cert_path or "").strip()
        self._client_key_path = (client_key_path or "").strip()
        self._allow_insecure = allow_insecure
        self._environment = (environment or "development").strip().lower()
        self._channel: grpc.Channel | None = None
        self._stub = None

    @staticmethod
    def _read_tls_file(path: str, label: str) -> bytes:
        try:
            with open(path, "rb") as handle:
                content = handle.read()
        except OSError as exc:
            raise ProvisionerClientError(
                f"Não foi possível ler {label} em {path}: {exc}",
                status_code=503,
            ) from exc
        if not content:
            raise ProvisionerClientError(
                f"Arquivo de {label} vazio: {path}",
                status_code=503,
            )
        return content

    def _ensure_channel(self):
        if self._stub is not None:
            return self._stub

        tls_paths = (
            self._ca_cert_path,
            self._client_cert_path,
            self._client_key_path,
        )
        configured = [bool(path) for path in tls_paths]
        if any(configured) and not all(configured):
            raise ProvisionerClientError(
                "Configuração mTLS parcial: configure juntos "
                "PROVISIONER_GRPC_CA_CERT_PATH, "
                "PROVISIONER_GRPC_CLIENT_CERT_PATH e "
                "PROVISIONER_GRPC_CLIENT_KEY_PATH.",
                status_code=503,
            )
        if self._allow_insecure and self._environment == "production":
            raise ProvisionerClientError(
                "PROVISIONER_GRPC_ALLOW_INSECURE não é permitido em produção.",
                status_code=503,
            )
        if all(configured):
            credentials = grpc.ssl_channel_credentials(
                root_certificates=self._read_tls_file(
                    self._ca_cert_path, "CA"
                ),
                private_key=self._read_tls_file(
                    self._client_key_path, "chave do cliente"
                ),
                certificate_chain=self._read_tls_file(
                    self._client_cert_path, "certificado do cliente"
                ),
            )
            channel = grpc.secure_channel(self._target, credentials)
        elif self._allow_insecure:
            channel = grpc.insecure_channel(self._target)
        else:
            raise ProvisionerClientError(
                "Canal gRPC inseguro recusado: configure TLS/mTLS ou, apenas "
                "em desenvolvimento, PROVISIONER_GRPC_ALLOW_INSECURE=true.",
                status_code=503,
            )
        self._channel = channel
        self._stub = linx_docker_provisioner_pb2_grpc.DockerProvisionerStub(
            channel
        )
        return self._stub

    def provision(
        self,
        app_id: str,
        *,
        tenant_plan: str = "",
        credential_version: int = 0,
        app_service_token: str = "",
        rabbit_url: str = "",
        mqtt_username: str = "",
        mqtt_password: str = "",
        previous_app_service_token: str = "",
        app_service_token_grace_until: str = "",
    ) -> ProvisionedApplication:
        """Chama o provisioner e converte a resposta para o domínio local."""
        if not self._provisioner_service_token:
            raise ProvisionerClientError(
                "Provisioner service token is not configured",
                status_code=503,
            )

        request_cls = getattr(
            linx_docker_provisioner_pb2,
            "ProvisionApplicationRequest",
        )
        request_kwargs: dict[str, object] = {
            "app_id": app_id,
            "tenant_plan": tenant_plan or "",
        }
        # Compatibilidade com stubs/provisioners antigos: campos novos só
        # são preenchidos quando suportados pelo contrato carregado.
        fields = getattr(request_cls, "DESCRIPTOR", None)
        field_names = (
            {field.name for field in fields.fields}
            if fields is not None
            else set()
        )
        optional = {
            "credential_version": int(credential_version or 0),
            "app_service_token": app_service_token or "",
            "rabbit_url": rabbit_url or "",
            "mqtt_username": mqtt_username or "",
            "mqtt_password": mqtt_password or "",
            "previous_app_service_token": previous_app_service_token or "",
            "app_service_token_grace_until": (
                app_service_token_grace_until or ""
            ),
        }
        for name, value in optional.items():
            if not field_names or name in field_names:
                request_kwargs[name] = value
        request = request_cls(**request_kwargs)
        metadata = (
            ("authorization", f"Bearer {self._provisioner_service_token}"),
        )

        try:
            stub = self._ensure_channel()
            response = stub.ProvisionApplication(
                request,
                metadata=metadata,
                timeout=self._timeout,
            )
        except grpc.RpcError as exc:
            status_code = _GRPC_TO_HTTP_STATUS.get(
                exc.code(), _DEFAULT_HTTP_STATUS
            )
            details = exc.details() or str(exc)
            raise ProvisionerClientError(
                f"Provisioner error: {details}",
                status_code=status_code,
                grpc_code=exc.code(),
            ) from exc

        return ProvisionedApplication(
            container_id=response.container_id,
            port=response.port,
            network=response.network,
            image=response.image,
            status=response.status,
            created=response.created,
            mqtt_topic=response.mqtt_topic,
            applied_credential_version=int(
                getattr(response, "applied_credential_version", 0) or 0
            ),
            applied_token_fingerprint=str(
                getattr(response, "applied_token_fingerprint", "") or ""
            ),
        )

    def deprovision(self, app_id: str) -> DeprovisionedApplication:
        """Remove container e rede dedicada da aplicação."""
        if not self._provisioner_service_token:
            raise ProvisionerClientError(
                "Provisioner service token is not configured",
                status_code=503,
            )

        request_cls = getattr(
            linx_docker_provisioner_pb2,
            "DeprovisionApplicationRequest",
        )
        request = request_cls(app_id=app_id)
        metadata = (
            ("authorization", f"Bearer {self._provisioner_service_token}"),
        )

        try:
            stub = self._ensure_channel()
            response = stub.DeprovisionApplication(
                request,
                metadata=metadata,
                timeout=self._timeout,
            )
        except grpc.RpcError as exc:
            status_code = _GRPC_TO_HTTP_STATUS.get(
                exc.code(), _DEFAULT_HTTP_STATUS
            )
            details = exc.details() or str(exc)
            raise ProvisionerClientError(
                f"Provisioner error: {details}",
                status_code=status_code,
                grpc_code=exc.code(),
            ) from exc

        return DeprovisionedApplication(
            network=response.network,
            removed=response.removed,
            containers_removed=response.containers_removed,
        )

    def close(self) -> None:
        """Fecha o canal gRPC (chamado no shutdown da aplicação)."""
        if self._channel is not None:
            self._channel.close()
            self._channel = None
            self._stub = None
