"""Garante que o Client Agent só aceita JWTs de acesso (type=access)."""

from collections.abc import Generator
from unittest.mock import patch

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from jose import jwt
from starlette.testclient import TestClient

from agent.main import app

ME_URL = "/api/v1/agent/me"


def _private_pem(key: rsa.RSAPrivateKey) -> str:
    return key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")


@pytest.fixture(scope="module")
def rsa_keys() -> tuple[str, str]:
    private_key = rsa.generate_private_key(
        public_exponent=65537, key_size=2048
    )
    public_pem = (
        private_key.public_key()
        .public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode("utf-8")
    )
    return _private_pem(private_key), public_pem


@pytest.fixture
def client(
    monkeypatch: pytest.MonkeyPatch, rsa_keys: tuple[str, str]
) -> Generator[TestClient, None, None]:
    monkeypatch.setenv("JWT_PUBLIC_KEY", rsa_keys[1])
    with patch("agent.main.SaasGrpcClient") as saas_client:
        saas_client.return_value.check_connectivity.return_value = True
        with TestClient(app) as test_client:
            yield test_client


def _request(client: TestClient, token: str):
    return client.get(ME_URL, headers={"Authorization": f"Bearer {token}"})


def test_access_token_is_accepted(
    client: TestClient, rsa_keys: tuple[str, str]
) -> None:
    token = jwt.encode(
        {"sub": "alice", "type": "access"},
        rsa_keys[0],
        algorithm="RS256",
    )

    response = _request(client, token)

    assert response.status_code == 200


def test_refresh_token_is_rejected(
    client: TestClient, rsa_keys: tuple[str, str]
) -> None:
    token = jwt.encode(
        {"sub": "alice", "type": "refresh"},
        rsa_keys[0],
        algorithm="RS256",
    )

    response = _request(client, token)

    assert response.status_code == 401


def test_token_without_type_is_rejected(
    client: TestClient, rsa_keys: tuple[str, str]
) -> None:
    token = jwt.encode(
        {"sub": "alice"},
        rsa_keys[0],
        algorithm="RS256",
    )

    response = _request(client, token)

    assert response.status_code == 401
