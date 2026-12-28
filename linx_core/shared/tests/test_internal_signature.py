"""Testes de assinatura HMAC de chamadas internas (#439)."""

from linx_shared.security.internal_signature import (
    EDGE_SIGNATURE_HEADER,
    EDGE_TIMESTAMP_HEADER,
    sign_internal_request,
    verify_internal_signature,
)

SECRET = "edge-internal-signing-secret-0123456789abcdef"


def test_signature_roundtrip():
    body = b'{"key":"value"}'
    headers = sign_internal_request(
        SECRET, "POST", "/internal/v1/api-credentials/validate", body
    )
    assert verify_internal_signature(
        SECRET,
        "POST",
        "/internal/v1/api-credentials/validate",
        body,
        timestamp=headers[EDGE_TIMESTAMP_HEADER],
        signature=headers[EDGE_SIGNATURE_HEADER],
    )


def test_signature_rejects_body_path_method_and_old_timestamp():
    body = b'{"key":"value"}'
    headers = sign_internal_request(
        SECRET, "POST", "/internal/v1/api-credentials/validate", body
    )
    ts = headers[EDGE_TIMESTAMP_HEADER]
    sig = headers[EDGE_SIGNATURE_HEADER]

    assert not verify_internal_signature(
        SECRET,
        "POST",
        "/internal/v1/api-credentials/validate",
        b'{"key":"other"}',
        timestamp=ts,
        signature=sig,
    )
    assert not verify_internal_signature(
        SECRET,
        "POST",
        "/internal/v1/other",
        body,
        timestamp=ts,
        signature=sig,
    )
    assert not verify_internal_signature(
        SECRET,
        "GET",
        "/internal/v1/api-credentials/validate",
        body,
        timestamp=ts,
        signature=sig,
    )
    assert not verify_internal_signature(
        SECRET,
        "POST",
        "/internal/v1/api-credentials/validate",
        body,
        timestamp=ts,
        signature=sig,
        now=int(ts) + 120,
    )
