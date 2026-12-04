"""Chaves e tickets de teste para o WebSocket autenticado."""

import time

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

_private_key = rsa.generate_private_key(
    public_exponent=65537,
    key_size=2048,
)
PRIVATE_KEY_PEM = _private_key.private_bytes(
    encoding=serialization.Encoding.PEM,
    format=serialization.PrivateFormat.PKCS8,
    encryption_algorithm=serialization.NoEncryption(),
).decode("utf-8")
PUBLIC_KEY_PEM = (
    _private_key.public_key()
    .public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    .decode("utf-8")
)

JWT_ISSUER = "linx-identity-api"
WS_TICKET_AUDIENCE = "linx-telemetry"


def make_ws_ticket(
    app_id: str = "app-abc123",
    *,
    sub: str = "user-1",
    token_type: str = "ws",
    ttl_seconds: int = 60,
    issuer: str | None = JWT_ISSUER,
    audience: str | None = WS_TICKET_AUDIENCE,
    include_exp: bool = True,
    include_app_id: bool = True,
) -> str:
    now = int(time.time())
    claims: dict = {
        "sub": sub,
        "type": token_type,
        "iat": now,
    }
    if issuer is not None:
        claims["iss"] = issuer
    if audience is not None:
        claims["aud"] = audience
    if include_exp:
        claims["exp"] = now + ttl_seconds
    if include_app_id:
        claims["app_id"] = app_id
    return jwt.encode(
        claims,
        PRIVATE_KEY_PEM,
        algorithm="RS256",
    )
