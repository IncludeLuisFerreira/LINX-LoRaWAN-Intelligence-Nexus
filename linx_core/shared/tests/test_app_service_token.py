"""Testes da credencial interna derivada por aplicação (#367)."""

import base64
import os
from pathlib import Path

import pytest

from linx_shared.app_service_token import (
    app_service_token_matches,
    derive_app_service_token,
)

APP_A = "3d7f1a8e-3f4b-4f0a-9b7c-2e1d9a8b7c6d"
APP_B = "8a2b4c6d-1e3f-4a5b-8c7d-9e0f1a2b3c4d"
PEPPER = "test-app-service-token-pepper-0123456789"
OTHER_PEPPER = "another-app-service-token-pepper-0123456789"

SKIPPED_DIRS = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "dist",
    "build",
    ".cache",
    "site-packages",
    "docs",
    ".superpowers",
}


def test_derive_is_deterministic():
    assert derive_app_service_token(APP_A, PEPPER) == (
        derive_app_service_token(APP_A, PEPPER)
    )


def test_derive_differs_per_app():
    assert derive_app_service_token(APP_A, PEPPER) != (
        derive_app_service_token(APP_B, PEPPER)
    )


def test_derive_differs_per_pepper():
    assert derive_app_service_token(APP_A, PEPPER) != (
        derive_app_service_token(APP_A, OTHER_PEPPER)
    )


def test_derive_is_base64url_without_padding():
    token = derive_app_service_token(APP_A, PEPPER)

    assert len(token) == 43
    assert "=" not in token
    assert base64.urlsafe_b64decode(token + "=").__len__() == 32


def test_matches_only_its_own_app_token():
    token_a = derive_app_service_token(APP_A, PEPPER)
    token_b = derive_app_service_token(APP_B, PEPPER)

    assert app_service_token_matches(token_a, APP_A, PEPPER)
    assert not app_service_token_matches(token_a, APP_B, PEPPER)
    assert not app_service_token_matches(token_b, APP_A, PEPPER)


def test_matches_rejects_empty_values():
    token = derive_app_service_token(APP_A, PEPPER)

    assert not app_service_token_matches("", APP_A, PEPPER)
    assert not app_service_token_matches(token, APP_A, "")
    assert not app_service_token_matches(token, "", PEPPER)


@pytest.mark.parametrize("app_id", ["", "   ", None])
def test_derive_rejects_empty_app_id(app_id):
    with pytest.raises(ValueError):
        derive_app_service_token(app_id, PEPPER)


def test_derive_rejects_empty_pepper():
    with pytest.raises(ValueError):
        derive_app_service_token(APP_A, "")


def test_no_global_token_anywhere():
    """Garante que o token global de tenant foi removido do repositório.

    O nome proibido é montado em runtime para que este próprio teste não
    conte como ocorrência na varredura.
    """
    forbidden = "TENANT_" + "SERVICE_TOKEN"
    repo_root = Path(__file__).resolve().parents[3]

    offenders: list[str] = []
    for dirpath, dirnames, filenames in os.walk(repo_root):
        dirnames[:] = [
            name
            for name in dirnames
            if name not in SKIPPED_DIRS and not name.endswith(".egg-info")
        ]
        for filename in filenames:
            path = Path(dirpath) / filename
            try:
                content = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            if forbidden in content:
                offenders.append(str(path.relative_to(repo_root)))

    assert offenders == []
