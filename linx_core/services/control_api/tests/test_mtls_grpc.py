"""Teste de mTLS positivo: handshake real cliente → servidor (#336, review)."""

import datetime
import ipaddress
from typing import Any
from uuid import uuid4

import grpc
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from linx_shared.grpc import linx_agent_pb2, linx_agent_pb2_grpc
from sqlalchemy.orm import Session

from control_api.grpc_server import ControlAgentServicer, create_grpc_server
from control_api.models import Rule

# Mesmo token do conftest/teste de integração.
VALID_TOKEN = "a" * 32


def _name(common_name: str) -> x509.Name:
    return x509.Name(
        [
            x509.NameAttribute(NameOID.COMMON_NAME, common_name),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "LINX"),
        ]
    )


def _write_pem(path, pem: bytes) -> str:
    path.write_bytes(pem)
    return str(path)


def _generate_mtls_certs(tmp_path) -> tuple[dict[str, str], tuple[bytes, Any]]:
    """Gera CA + servidor + cliente autoassinados (cryptography)."""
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

    def _leaf(common_name: str, is_client: bool):
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        builder = (
            x509.CertificateBuilder()
            .subject_name(_name(common_name))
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
                x509.KeyUsage(
                    digital_signature=True,
                    content_commitment=False,
                    key_encipherment=True,
                    data_encipherment=False,
                    key_agreement=False,
                    key_cert_sign=False,
                    crl_sign=False,
                    encipher_only=False,
                    decipher_only=False,
                ),
                critical=True,
            )
        )
        if is_client:
            builder = builder.add_extension(
                x509.ExtendedKeyUsage(
                    [x509.oid.ExtendedKeyUsageOID.CLIENT_AUTH]
                ),
                critical=True,
            )
        else:
            san = x509.SubjectAlternativeName(
                [
                    x509.DNSName("localhost"),
                    x509.IPAddress(ipaddress.IPv4Address("127.0.0.1")),
                ]
            )
            builder = builder.add_extension(san, critical=False)
        return key, builder.sign(ca_key, hashes.SHA256())

    server_key, server_cert = _leaf("control_api", is_client=False)
    client_key, client_cert = _leaf("linx-tenant-agent", is_client=True)

    def _priv(key) -> bytes:
        return key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )

    server_paths = {
        "ca_cert_path": _write_pem(
            tmp_path / "ca.crt",
            ca_cert.public_bytes(serialization.Encoding.PEM),
        ),
        "cert_chain_path": _write_pem(
            tmp_path / "server.crt",
            server_cert.public_bytes(serialization.Encoding.PEM),
        ),
        "private_key_path": _write_pem(
            tmp_path / "server.key", _priv(server_key)
        ),
    }
    return server_paths, (
        _priv(client_key),
        client_cert.public_bytes(serialization.Encoding.PEM),
    )


@pytest.fixture
def db_with_rule(db_session) -> Rule:
    from uuid import uuid4

    from linx_shared.models.application import Application
    from linx_shared.models.tenant import Tenant

    tenant = Tenant(id=uuid4(), name="ACME")
    application = Application(id=uuid4(), tenant_id=tenant.id, name="Fábrica")
    rule = Rule(
        tenant_id=tenant.id,
        application_id=application.id,
        sensor_field="temperature",
        operator=">",
        threshold=50.0,
        action_type="telegram",
    )
    db_session.add_all([tenant, application])
    db_session.flush()
    db_session.add(rule)
    db_session.commit()
    return rule


def test_mtls_handshake_succeeds_and_serves_report_violation(
    tmp_path, db_with_rule
):
    """Certs válidos: handshake mTLS ok e RPC responde UNAUTHENTICATED.

    Prova que as credenciais do servidor são aceitas pelo grpcio real e
    exigem certificado de cliente — o erro de assinatura da API de
    credentials abortaria o startup antes de qualquer chamada.
    """
    certs, client_pem = _generate_mtls_certs(tmp_path)

    servicer = ControlAgentServicer(session_factory=lambda: db_with_rule)
    servicer._expected_token = VALID_TOKEN
    server = create_grpc_server(
        servicer,
        host="127.0.0.1",
        port=0,
        ca_cert_path=certs["ca_cert_path"],
        cert_chain_path=certs["cert_chain_path"],
        private_key_path=certs["private_key_path"],
    )
    port = server.add_secure_port(
        "127.0.0.1:0",
        create_grpc_server.__globals__["_build_server_credentials"](
            certs["ca_cert_path"],
            certs["cert_chain_path"],
            certs["private_key_path"],
        ),
    )
    assert port != 0
    server.start()
    try:
        client_key_pem, client_cert_pem = client_pem
        credentials = grpc.ssl_channel_credentials(
            root_certificates=open(certs["ca_cert_path"], "rb").read(),
            certificate_chain=client_cert_pem,
            private_key=client_key_pem,
        )
        channel = grpc.secure_channel(f"localhost:{port}", credentials)
        grpc.channel_ready_future(channel).result(timeout=10)

        stub = linx_agent_pb2_grpc.AgentBridgeStub(channel)
        with pytest.raises(grpc.RpcError) as excinfo:
            stub.ReportViolation(
                linx_agent_pb2.Violation(  # type: ignore[attr-defined]
                    rule_id=str(db_with_rule.id),
                    dev_eui="AABBCCDDEEFF0011",
                    message="x",
                    violation_id=str(uuid4()),
                )
            )
        assert excinfo.value.code() == grpc.StatusCode.UNAUTHENTICATED
    finally:
        server.stop(0)


def test_mtls_partial_configuration_fails(tmp_path):
    from control_api.grpc_server import create_grpc_server

    cert = tmp_path / "cert.pem"
    cert.write_text("not-a-real-cert")

    with pytest.raises(RuntimeError):
        create_grpc_server(
            ControlAgentServicer(session_factory=Session),
            host="127.0.0.1",
            port=0,
            ca_cert_path=str(cert),
        )
