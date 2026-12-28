from concurrent import futures
from contextlib import contextmanager

import grpc
import pytest

from linx_shared.clients.docker_provisioner import (
    DockerProvisionerClient,
    ProvisionerClientError,
)
from linx_shared.grpc import (
    linx_docker_provisioner_pb2,
    linx_docker_provisioner_pb2_grpc,
)

TOKEN = "test-service-token-0123456789abcdef"
APP_ID = "3d7f1a8e-3f4b-4f0a-9b7c-2e1d9a8b7c6d"
RESPONSE_CLS = getattr(
    linx_docker_provisioner_pb2, "ProvisionApplicationResponse"
)
DEPROVISION_RESPONSE_CLS = getattr(
    linx_docker_provisioner_pb2, "DeprovisionApplicationResponse"
)


class FakeProvisionerServicer(
    linx_docker_provisioner_pb2_grpc.DockerProvisionerServicer
):
    def __init__(self, *, error_code=None) -> None:
        self.error_code = error_code
        self.requests: list[str] = []
        self.deprovision_requests: list[str] = []
        self.metadata: list[tuple[str, str]] = []

    def ProvisionApplication(self, request, context):
        self.requests.append(request.app_id)
        self.metadata = list(context.invocation_metadata())
        if self.error_code is not None:
            context.abort(self.error_code, "boom")

        return RESPONSE_CLS(
            container_id="container-1",
            port=8200,
            network=f"linx-app-{request.app_id}",
            image="linx-tenant-app:latest",
            status="running",
            created=True,
            mqtt_topic=f"application/{request.app_id}/device/+/event/up",
        )

    def DeprovisionApplication(self, request, context):
        self.deprovision_requests.append(request.app_id)
        self.metadata = list(context.invocation_metadata())
        if self.error_code is not None:
            context.abort(self.error_code, "boom")

        return DEPROVISION_RESPONSE_CLS(
            network=f"linx-app-{request.app_id}",
            removed=True,
            containers_removed=1,
        )


@contextmanager
def _serve(servicer):
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=2))
    linx_docker_provisioner_pb2_grpc.add_DockerProvisionerServicer_to_server(
        servicer, server
    )
    port = server.add_insecure_port("127.0.0.1:0")
    server.start()
    try:
        yield f"127.0.0.1:{port}"
    finally:
        server.stop(0)


def _client(target: str, *, provisioner_service_token: str = TOKEN):
    return DockerProvisionerClient(
        target=target,
        provisioner_service_token=provisioner_service_token,
        timeout=2.0,
        allow_insecure=True,
    )


def test_provision_sends_app_id_and_bearer_token():
    servicer = FakeProvisionerServicer()

    with _serve(servicer) as target:
        client = _client(target)
        try:
            result = client.provision(APP_ID)
        finally:
            client.close()

    assert servicer.requests == [APP_ID]
    assert ("authorization", f"Bearer {TOKEN}") in servicer.metadata
    assert result.container_id == "container-1"
    assert result.port == 8200
    assert result.network == f"linx-app-{APP_ID}"
    assert result.image == "linx-tenant-app:latest"
    assert result.status == "running"
    assert result.created is True
    assert result.mqtt_topic == (f"application/{APP_ID}/device/+/event/up")


@pytest.mark.parametrize(
    ("grpc_code", "http_status"),
    [
        (grpc.StatusCode.UNAVAILABLE, 503),
        (grpc.StatusCode.DEADLINE_EXCEEDED, 504),
        (grpc.StatusCode.RESOURCE_EXHAUSTED, 503),
        (grpc.StatusCode.ABORTED, 409),
        (grpc.StatusCode.UNAUTHENTICATED, 502),
        (grpc.StatusCode.PERMISSION_DENIED, 502),
        (grpc.StatusCode.INVALID_ARGUMENT, 502),
        (grpc.StatusCode.FAILED_PRECONDITION, 502),
        (grpc.StatusCode.INTERNAL, 502),
        (grpc.StatusCode.UNKNOWN, 502),
    ],
)
def test_provision_maps_grpc_errors(grpc_code, http_status):
    servicer = FakeProvisionerServicer(error_code=grpc_code)

    with _serve(servicer) as target:
        client = _client(target)
        try:
            with pytest.raises(ProvisionerClientError) as exc_info:
                client.provision(APP_ID)
        finally:
            client.close()

    assert exc_info.value.status_code == http_status
    assert exc_info.value.grpc_code == grpc_code


def test_provision_fails_closed_without_provisioner_service_token():
    client = DockerProvisionerClient(
        target="127.0.0.1:1",
        provisioner_service_token="",
        timeout=0.1,
    )
    try:
        with pytest.raises(ProvisionerClientError) as exc_info:
            client.provision(APP_ID)
    finally:
        client.close()

    assert exc_info.value.status_code == 503
    assert exc_info.value.grpc_code is None


def test_deprovision_sends_app_id_and_bearer_token():
    servicer = FakeProvisionerServicer()

    with _serve(servicer) as target:
        client = _client(target)
        try:
            result = client.deprovision(APP_ID)
        finally:
            client.close()

    assert servicer.deprovision_requests == [APP_ID]
    assert ("authorization", f"Bearer {TOKEN}") in servicer.metadata
    assert result.network == f"linx-app-{APP_ID}"
    assert result.removed is True
    assert result.containers_removed == 1


def test_deprovision_fails_closed_without_provisioner_service_token():
    client = DockerProvisionerClient(
        target="127.0.0.1:1",
        provisioner_service_token="",
        timeout=0.1,
    )
    try:
        with pytest.raises(ProvisionerClientError) as exc_info:
            client.deprovision(APP_ID)
    finally:
        client.close()

    assert exc_info.value.status_code == 503
    assert exc_info.value.grpc_code is None


def test_client_fails_closed_without_tls_or_allow_insecure():
    client = DockerProvisionerClient(
        target="127.0.0.1:1",
        provisioner_service_token=TOKEN,
        timeout=0.1,
    )
    try:
        with pytest.raises(ProvisionerClientError) as exc_info:
            client.provision(APP_ID)
    finally:
        client.close()

    assert exc_info.value.status_code == 503
    assert exc_info.value.grpc_code is None


def test_client_rejects_partial_tls_paths(tmp_path):
    ca = tmp_path / "ca.crt"
    ca.write_text("not-used")
    client = DockerProvisionerClient(
        target="127.0.0.1:1",
        provisioner_service_token=TOKEN,
        timeout=0.1,
        ca_cert_path=str(ca),
    )
    try:
        with pytest.raises(ProvisionerClientError, match="parcial"):
            client.provision(APP_ID)
    finally:
        client.close()


def test_client_mtls_real_handshake(tmp_path):
    import datetime
    import ipaddress

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    def _name(cn: str) -> x509.Name:
        return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])

    now = datetime.datetime.now(datetime.timezone.utc)
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(_name("linx-test-ca"))
        .issuer_name(_name("linx-test-ca"))
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(
            x509.BasicConstraints(ca=True, path_length=None), critical=True
        )
        .sign(ca_key, hashes.SHA256())
    )

    def _leaf(cn: str, *, client: bool):
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        builder = (
            x509.CertificateBuilder()
            .subject_name(_name(cn))
            .issuer_name(ca_cert.subject)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now)
            .not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(
                x509.BasicConstraints(ca=False, path_length=None),
                critical=True,
            )
            .add_extension(
                x509.ExtendedKeyUsage(
                    [
                        (
                            ExtendedKeyUsageOID.CLIENT_AUTH
                            if client
                            else ExtendedKeyUsageOID.SERVER_AUTH
                        )
                    ]
                ),
                critical=True,
            )
        )
        if not client:
            builder = builder.add_extension(
                x509.SubjectAlternativeName(
                    [
                        x509.DNSName("localhost"),
                        x509.IPAddress(ipaddress.IPv4Address("127.0.0.1")),
                    ]
                ),
                critical=False,
            )
        return key, builder.sign(ca_key, hashes.SHA256())

    def _write(path, data: bytes) -> str:
        path.write_bytes(data)
        return str(path)

    def _pem_key(key) -> bytes:
        return key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )

    server_key, server_cert = _leaf("docker-provisioner", client=False)
    client_key, client_cert = _leaf("linx-client", client=True)
    ca_path = _write(
        tmp_path / "ca.crt",
        ca_cert.public_bytes(serialization.Encoding.PEM),
    )
    server_cert_path = _write(
        tmp_path / "server.crt",
        server_cert.public_bytes(serialization.Encoding.PEM),
    )
    server_key_path = _write(tmp_path / "server.key", _pem_key(server_key))
    client_cert_path = _write(
        tmp_path / "client.crt",
        client_cert.public_bytes(serialization.Encoding.PEM),
    )
    client_key_path = _write(tmp_path / "client.key", _pem_key(client_key))

    servicer = FakeProvisionerServicer()
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=2))
    linx_docker_provisioner_pb2_grpc.add_DockerProvisionerServicer_to_server(
        servicer, server
    )
    creds = grpc.ssl_server_credentials(
        [
            (
                open(server_key_path, "rb").read(),
                open(server_cert_path, "rb").read(),
            )
        ],
        root_certificates=open(ca_path, "rb").read(),
        require_client_auth=True,
    )
    port = server.add_secure_port("127.0.0.1:0", creds)
    server.start()
    client = DockerProvisionerClient(
        target=f"localhost:{port}",
        provisioner_service_token=TOKEN,
        timeout=2.0,
        ca_cert_path=ca_path,
        client_cert_path=client_cert_path,
        client_key_path=client_key_path,
    )
    try:
        result = client.provision(APP_ID)
        assert result.container_id == "container-1"
        assert ("authorization", f"Bearer {TOKEN}") in servicer.metadata
    finally:
        client.close()
        server.stop(0)


def test_client_rejects_allow_insecure_in_production():
    client = DockerProvisionerClient(
        target="127.0.0.1:1",
        provisioner_service_token=TOKEN,
        timeout=0.1,
        allow_insecure=True,
        environment="production",
    )
    try:
        with pytest.raises(ProvisionerClientError, match="produção"):
            client.provision(APP_ID)
    finally:
        client.close()
