"""Helpers compartilhados de JWT forjado usados pelos testes de segurança."""

import base64
import json
from datetime import datetime, timezone
from uuid import uuid4

from identity_api.security import JWT_ISSUER, REFRESH_TOKEN_AUDIENCE


def now() -> int:
    return int(datetime.now(timezone.utc).timestamp())


def base64url_json(value: dict) -> str:
    raw = json.dumps(value, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def encode_alg_none(
    token_type: str = "refresh",
    *,
    audience: str = REFRESH_TOKEN_AUDIENCE,
) -> str:
    """Token forjado com header alg:none e assinatura vazia.

    A audiência depende do tipo: access usa ``ACCESS_TOKEN_AUDIENCE`` e
    refresh usa ``REFRESH_TOKEN_AUDIENCE``, para que o teste isole o ataque
    ``alg:none`` em vez de falhar por audiência errada.
    """
    issued_at = now()
    header = {"alg": "none", "typ": "JWT"}
    claims = {
        "sub": str(uuid4()),
        "type": token_type,
        "jti": str(uuid4()),
        "iat": issued_at,
        "exp": issued_at + 604800,
        "iss": JWT_ISSUER,
        "aud": audience,
    }
    return f"{base64url_json(header)}.{base64url_json(claims)}."


__all__ = ["base64url_json", "encode_alg_none", "now"]
