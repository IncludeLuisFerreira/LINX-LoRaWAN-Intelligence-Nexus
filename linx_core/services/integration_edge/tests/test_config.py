"""Testes da configuração obrigatória do integration_edge."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from integration_edge.config import Settings


def test_requires_edge_service_token_and_pepper(monkeypatch):
    monkeypatch.delenv("EDGE_SERVICE_TOKEN", raising=False)
    monkeypatch.delenv("APP_SERVICE_TOKEN_PEPPER", raising=False)

    with pytest.raises(ValidationError, match="EDGE_SERVICE_TOKEN"):
        Settings(
            _env_file=None,
            app_service_token_pepper="pepper-0123456789abcdef0123456789",
        )
    with pytest.raises(ValidationError, match="APP_SERVICE_TOKEN_PEPPER"):
        Settings(
            _env_file=None,
            edge_service_token="edge-token-0123456789abcdef0123456789",
        )
    with pytest.raises(ValidationError, match="EDGE_SERVICE_TOKEN"):
        Settings(
            _env_file=None,
            edge_service_token="   ",
            app_service_token_pepper="pepper-0123456789abcdef0123456789",
        )


def test_accepts_configured_tokens(monkeypatch):
    monkeypatch.delenv("EDGE_SERVICE_TOKEN", raising=False)
    monkeypatch.delenv("APP_SERVICE_TOKEN_PEPPER", raising=False)

    settings = Settings(
        _env_file=None,
        edge_service_token="edge-token-0123456789abcdef0123456789",
        app_service_token_pepper="pepper-0123456789abcdef0123456789",
    )

    assert settings.edge_service_token.startswith("edge-token")
    assert settings.app_service_token_pepper.startswith("pepper")
