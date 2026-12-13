"""Segredos compartilhados da plataforma (#375)."""

from linx_shared.security.secrets import (
    APP_SERVICE_TOKEN_PEPPER_ENV,
    HASH_VERSION,
    KEY_PREFIX,
    PREFIX_RANDOM_LENGTH,
    RANDOM_BYTES,
    SCOPE_ALLOWLIST,
    app_service_token_matches,
    derive_app_service_token,
    generate_api_key,
    hash_api_key,
    parse_api_key_prefix,
    validate_scopes,
    verify_api_key,
)

__all__ = [
    "APP_SERVICE_TOKEN_PEPPER_ENV",
    "HASH_VERSION",
    "KEY_PREFIX",
    "PREFIX_RANDOM_LENGTH",
    "RANDOM_BYTES",
    "SCOPE_ALLOWLIST",
    "app_service_token_matches",
    "derive_app_service_token",
    "generate_api_key",
    "hash_api_key",
    "parse_api_key_prefix",
    "validate_scopes",
    "verify_api_key",
]
