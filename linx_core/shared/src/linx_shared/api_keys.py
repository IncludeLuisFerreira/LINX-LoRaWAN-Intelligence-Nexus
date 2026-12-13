"""Shim de retrocompatibilidade dos helpers de chave de API (#375).

As implementações canônicas vivem em ``linx_shared.security.secrets``. Este
módulo é mantido para não quebrar importadores históricos (``integration_edge``
usa ``key_prefix_from_key``). ``key_prefix_from_key`` é um alias de
``parse_api_key_prefix``.
"""

import hmac  # noqa: F401  (reexportado para monkeypatch histórico)

from linx_shared.security.secrets import (
    HASH_VERSION,
    KEY_PREFIX,
    PREFIX_RANDOM_LENGTH,
    RANDOM_BYTES,
    SCOPE_ALLOWLIST,
    generate_api_key,
    hash_api_key,
    parse_api_key_prefix,
    validate_scopes,
    verify_api_key,
)

key_prefix_from_key = parse_api_key_prefix

__all__ = [
    "HASH_VERSION",
    "KEY_PREFIX",
    "PREFIX_RANDOM_LENGTH",
    "RANDOM_BYTES",
    "SCOPE_ALLOWLIST",
    "generate_api_key",
    "hash_api_key",
    "key_prefix_from_key",
    "parse_api_key_prefix",
    "validate_scopes",
    "verify_api_key",
]
