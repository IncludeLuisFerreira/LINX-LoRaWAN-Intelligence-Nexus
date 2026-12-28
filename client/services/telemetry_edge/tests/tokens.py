"""Tokens derivados por aplicação para os testes do telemetry_edge."""

from linx_shared.security.secrets import derive_app_service_token

APP_PEPPER = "telemetry-edge-test-pepper-0123456789abcdef"


def token_for(app_id: str) -> str:
    return derive_app_service_token(app_id, APP_PEPPER)
