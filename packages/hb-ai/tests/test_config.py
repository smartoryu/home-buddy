"""Registry parsing, capability chains and environment overrides."""

from __future__ import annotations

import pytest

from hb_ai.config import ConfigError, load_registry

TOML = """
[providers.deepseek]
base_url = "https://api.deepseek.com"
model = "deepseek-flash"
vision = true
json_mode = "object"
thinking = "disabled"

[providers.visionless]
base_url = "https://example.invalid"
model = "text-only"
vision = false

[capabilities]
"text.parse" = ["deepseek", "visionless"]
"vision.receipt" = ["visionless", "deepseek"]
"""


@pytest.fixture()
def registry_file(tmp_path):  # type: ignore[no-untyped-def]
    path = tmp_path / "providers.toml"
    path.write_text(TOML)
    return path


def test_loads_providers_and_capabilities(registry_file, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test")
    monkeypatch.setenv("VISIONLESS_API_KEY", "sk-test")
    registry = load_registry(registry_file)

    deepseek = registry.provider("deepseek")
    assert deepseek.vision is True
    assert deepseek.thinking == "disabled"
    assert deepseek.key_env == "DEEPSEEK_API_KEY"
    assert registry.capabilities["text.parse"] == ("deepseek", "visionless")


def test_only_keyed_providers_are_in_the_chain(registry_file, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test")
    monkeypatch.delenv("VISIONLESS_API_KEY", raising=False)
    registry = load_registry(registry_file)

    assert [provider.name for provider in registry.chain("text.parse")] == ["deepseek"]


def test_vision_filter_drops_text_only_models(registry_file, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test")
    monkeypatch.setenv("VISIONLESS_API_KEY", "sk-test")
    registry = load_registry(registry_file)

    capable = registry.capable("vision.receipt", vision=True)
    assert [provider.name for provider in capable] == ["deepseek"]


def test_missing_key_is_an_explicit_error(registry_file, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("VISIONLESS_API_KEY", raising=False)
    registry = load_registry(registry_file)

    with pytest.raises(ConfigError, match="no provider with a key"):
        registry.chain("text.parse")


def test_unknown_capability_and_provider(registry_file, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test")
    registry = load_registry(registry_file)

    with pytest.raises(ConfigError, match="no providers configured"):
        registry.chain("audio.transcribe")
    with pytest.raises(ConfigError, match="unknown provider"):
        registry.provider("nope")


def test_missing_file() -> None:
    with pytest.raises(ConfigError, match="not found"):
        load_registry("/nonexistent/providers.toml")


def test_env_overrides_base_url_and_model(registry_file, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test")
    monkeypatch.setenv("AI_BASE_URL_OVERRIDES", '{"deepseek": "http://localhost:11434/v1"}')
    monkeypatch.setenv("AI_MODEL_OVERRIDES", '{"deepseek": "qwen2.5vl:7b"}')
    registry = load_registry(registry_file)

    deepseek = registry.provider("deepseek")
    assert deepseek.base_url == "http://localhost:11434/v1"
    assert deepseek.model == "qwen2.5vl:7b"


def test_malformed_override_json_is_rejected(registry_file, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setenv("AI_BASE_URL_OVERRIDES", "not json")
    with pytest.raises(ConfigError, match="valid JSON"):
        load_registry(registry_file)
