from pathlib import Path

import pytest

from agent.config import AgentSettings


def test_settings_have_no_app_id():
    settings = AgentSettings()
    assert not hasattr(settings, "app_id")


def test_settings_defaults(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.delenv("SERVICE_TOKEN", raising=False)
    monkeypatch.chdir(tmp_path)

    settings = AgentSettings()

    assert settings.jwt_public_key == ""
    assert settings.service_token == ""


def test_settings_read_service_token_from_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SERVICE_TOKEN", "shared-service-token")

    settings = AgentSettings()

    assert settings.service_token == "shared-service-token"
