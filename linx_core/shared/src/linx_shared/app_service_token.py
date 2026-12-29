"""Shim de retrocompatibilidade do token interno por aplicação (#375).

As implementações canônicas vivem em ``linx_shared.security.secrets``. Este
módulo é mantido para não quebrar importadores históricos
(``docker_provisioner``, ``grpc_server``).
"""

from linx_shared.security.secrets import (
    APP_SERVICE_TOKEN_PEPPER_ENV,
    app_service_token_matches,
    app_service_token_matches_grace,
    derive_app_service_token,
)

__all__ = [
    "APP_SERVICE_TOKEN_PEPPER_ENV",
    "app_service_token_matches",
    "app_service_token_matches_grace",
    "derive_app_service_token",
]
