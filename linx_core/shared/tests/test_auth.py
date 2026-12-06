from datetime import datetime, timedelta, timezone

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from linx_shared.auth import (
    ACCESS_TOKEN_AUDIENCE,
    JWT_ALGORITHM,
    JWT_ISSUER,
    InvalidAccessToken,
    decode_access_token,
)


def _key_pair():
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = private.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()
    public_pem = (
        private.public_key()
        .public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode()
    )
    return private_pem, public_pem


def _token(private_pem: str, **overrides):
    now = datetime.now(timezone.utc)
    claims = {
        "sub": "3f1b6d3a-6c2e-4a1f-9c8b-2f0d5a7e1b44",
        "type": "access",
        "iss": JWT_ISSUER,
        "aud": ACCESS_TOKEN_AUDIENCE,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=15)).timestamp()),
    }
    claims.update(overrides)
    return jwt.encode(claims, private_pem, algorithm=JWT_ALGORITHM)


def test_decode_access_token_returns_claims():
    private_pem, public_pem = _key_pair()
    claims = decode_access_token(_token(private_pem), public_pem)
    assert claims["type"] == "access"
    assert claims["sub"].startswith("3f1b6d3a")


def test_decode_rejects_expired_token():
    private_pem, public_pem = _key_pair()
    token = _token(private_pem, exp=1)
    with pytest.raises(InvalidAccessToken):
        decode_access_token(token, public_pem)


def test_decode_rejects_wrong_type():
    private_pem, public_pem = _key_pair()
    with pytest.raises(InvalidAccessToken):
        decode_access_token(_token(private_pem, type="refresh"), public_pem)


def test_decode_rejects_missing_sub():
    private_pem, public_pem = _key_pair()
    with pytest.raises(InvalidAccessToken):
        decode_access_token(_token(private_pem, sub=None), public_pem)


def test_decode_rejects_wrong_issuer():
    private_pem, public_pem = _key_pair()
    with pytest.raises(InvalidAccessToken):
        decode_access_token(
            _token(private_pem, iss="other-issuer"), public_pem
        )


def test_decode_rejects_wrong_audience():
    private_pem, public_pem = _key_pair()
    with pytest.raises(InvalidAccessToken):
        decode_access_token(
            _token(private_pem, aud="other-audience"), public_pem
        )


def test_decode_rejects_wrong_key():
    private_pem, _ = _key_pair()
    _, other_public = _key_pair()
    with pytest.raises(InvalidAccessToken):
        decode_access_token(_token(private_pem), other_public)


def test_decode_rejects_hs256_algorithm_confusion():
    _, public_pem = _key_pair()
    token = jwt.encode(
        {
            "sub": "3f1b6d3a-6c2e-4a1f-9c8b-2f0d5a7e1b44",
            "type": "access",
            "exp": int(datetime.now(timezone.utc).timestamp()) + 60,
        },
        "not-the-rsa-key-" + "x" * 20,
        algorithm="HS256",
    )
    with pytest.raises(InvalidAccessToken):
        decode_access_token(token, public_pem)


def test_decode_rejects_alg_none():
    _, public_pem = _key_pair()
    token = jwt.encode(
        {
            "sub": "3f1b6d3a-6c2e-4a1f-9c8b-2f0d5a7e1b44",
            "type": "access",
            "exp": int(datetime.now(timezone.utc).timestamp()) + 60,
        },
        key=None,
        algorithm="none",
    )
    with pytest.raises(InvalidAccessToken):
        decode_access_token(token, public_pem)


def test_decode_rejects_missing_exp():
    private_pem, public_pem = _key_pair()
    now = datetime.now(timezone.utc)
    token = jwt.encode(
        {
            "sub": "3f1b6d3a-6c2e-4a1f-9c8b-2f0d5a7e1b44",
            "type": "access",
            "iat": int(now.timestamp()),
        },
        private_pem,
        algorithm=JWT_ALGORITHM,
    )
    with pytest.raises(InvalidAccessToken):
        decode_access_token(token, public_pem)


def test_decode_rejects_malformed_token():
    _, public_pem = _key_pair()
    with pytest.raises(InvalidAccessToken):
        decode_access_token("not-a-jwt", public_pem)
