"""Assinatura HMAC de chamadas internas sem token em trânsito (#439)."""

from __future__ import annotations

import hashlib
import hmac
import time

EDGE_TIMESTAMP_HEADER = "X-Linx-Edge-Timestamp"
EDGE_SIGNATURE_HEADER = "X-Linx-Edge-Signature"
MAX_CLOCK_SKEW_SECONDS = 60


def sign_internal_request(
    secret: str,
    method: str,
    path: str,
    body: bytes,
    *,
    timestamp: int | None = None,
) -> dict[str, str]:
    """Retorna headers de assinatura para uma requisição HTTP interna."""
    value = (secret or "").strip()
    if not value:
        raise ValueError("internal signing secret is required")
    ts = int(time.time() if timestamp is None else timestamp)
    message = f"{ts}.{method.upper()}.{path}.".encode("utf-8") + body
    signature = hmac.new(
        value.encode("utf-8"), message, hashlib.sha256
    ).hexdigest()
    return {
        EDGE_TIMESTAMP_HEADER: str(ts),
        EDGE_SIGNATURE_HEADER: signature,
    }


def verify_internal_signature(
    secret: str,
    method: str,
    path: str,
    body: bytes,
    *,
    timestamp: str | None,
    signature: str | None,
    now: int | None = None,
    max_skew_seconds: int = MAX_CLOCK_SKEW_SECONDS,
) -> bool:
    """Valida assinatura e janela temporal em tempo constante."""
    value = (secret or "").strip()
    if not value or not timestamp or not signature:
        return False
    try:
        ts = int(timestamp)
    except (TypeError, ValueError):
        return False
    reference = int(time.time() if now is None else now)
    if abs(reference - ts) > max_skew_seconds:
        return False
    message = f"{ts}.{method.upper()}.{path}.".encode("utf-8") + body
    expected = hmac.new(
        value.encode("utf-8"), message, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(signature, expected)
