import pytest
from pydantic import ValidationError

from app.core.config import Settings


def test_coreagent_provider_timeout_is_independent_and_defaults_to_120_seconds(monkeypatch):
    monkeypatch.setenv("ASSISTANT_CHAT_TIMEOUT_SECONDS", "60")
    settings = Settings(_env_file=None)

    assert settings.assistant_chat_timeout_seconds == 60
    assert settings.core_agent_provider_timeout_seconds == 120


def test_coreagent_provider_timeout_accepts_up_to_180_seconds(monkeypatch):
    monkeypatch.setenv("CORE_AGENT_PROVIDER_TIMEOUT_SECONDS", "180")
    settings = Settings(_env_file=None)

    assert settings.core_agent_provider_timeout_seconds == 180
    monkeypatch.setenv("CORE_AGENT_PROVIDER_TIMEOUT_SECONDS", "181")
    with pytest.raises(ValidationError):
        Settings(_env_file=None, CORE_AGENT_PROVIDER_TIMEOUT_SECONDS="181")
