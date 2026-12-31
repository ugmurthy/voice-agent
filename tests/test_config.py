import pytest

from voice_agent.config import Config


@pytest.mark.parametrize(
    "provider,mesh_key,openai_key,expected_provider,expected_key,expected_model",
    [
        ("", "mesh-only", "", "mesh", "mesh-only", "openai/gpt-4.1-mini"),
        ("", "mesh-key", "openai-key", "mesh", "mesh-key", "openai/gpt-4.1-mini"),
        ("", "", "openai-only", "openai", "openai-only", "gpt-4.1-mini"),
        ("openai", "mesh-key", "openai-key", "openai", "openai-key", "gpt-4.1-mini"),
        ("mesh", "", "openai-key", "mesh", "", "openai/gpt-4.1-mini"),
        ("openai", "mesh-key", "", "openai", "", "gpt-4.1-mini"),
        ("", "", "", "openai", "", "gpt-4.1-mini"),
    ],
)
def test_voice_provider_credentials_and_defaults(
    monkeypatch, provider, mesh_key, openai_key, expected_provider, expected_key, expected_model
):
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    monkeypatch.setenv("VOICE_LLM_PROVIDER", provider)
    monkeypatch.setenv("MESH_API_KEY", mesh_key)
    monkeypatch.setenv("OPENAI_API_KEY", openai_key)
    monkeypatch.delenv("VOICE_LLM_MODEL", raising=False)
    config = Config.from_env()
    assert (config.llm_provider, config.llm_key, config.model) == (
        expected_provider,
        expected_key,
        expected_model,
    )
    monkeypatch.setenv("VOICE_LLM_MODEL", "custom/model")
    assert Config.from_env().model == "custom/model"


def test_unknown_voice_provider_is_rejected(monkeypatch):
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    monkeypatch.setenv("VOICE_LLM_PROVIDER", "meshh")
    with pytest.raises(ValueError, match="VOICE_LLM_PROVIDER must be mesh or openai"):
        Config.from_env()
