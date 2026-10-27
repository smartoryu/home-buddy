"""Provider registry: who we can call, with which model, for which capability.

The registry is data (``providers.toml``) plus environment variables. Nothing here knows about
receipts or transactions — that is :mod:`hb_ai.extract`.
"""

from __future__ import annotations

import json
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

JsonMode = Literal["object", "schema"]

DEFAULT_PROVIDERS_FILE = Path(__file__).resolve().parents[3] / "providers.toml"


class ConfigError(Exception):
    """The registry is missing, malformed, or references an unknown provider."""


@dataclass(frozen=True, slots=True)
class ProviderConfig:
    name: str
    base_url: str
    model: str
    vision: bool = False
    json_mode: JsonMode = "object"
    thinking: str | None = None
    api_key_env: str | None = None
    extra_headers: dict[str, str] = field(default_factory=dict)

    @property
    def key_env(self) -> str:
        if self.api_key_env:
            return self.api_key_env
        return f"{self.name.upper().replace('-', '_')}_API_KEY"

    def api_key(self) -> str | None:
        value = os.environ.get(self.key_env, "").strip()
        return value or None

    def enabled(self) -> bool:
        return self.api_key() is not None


@dataclass(frozen=True, slots=True)
class Registry:
    providers: dict[str, ProviderConfig]
    capabilities: dict[str, tuple[str, ...]]

    def chain(self, capability: str) -> list[ProviderConfig]:
        """Providers for a capability, in priority order, skipping those without a key."""
        names = self.capabilities.get(capability)
        if not names:
            raise ConfigError(f"no providers configured for capability {capability!r}")
        resolved: list[ProviderConfig] = []
        for name in names:
            provider = self.providers.get(name)
            if provider is None:
                raise ConfigError(f"capability {capability!r} references unknown provider {name!r}")
            if provider.enabled():
                resolved.append(provider)
        if not resolved:
            keys = ", ".join(p.key_env for p in self.providers.values() if p.name in names)
            raise ConfigError(
                f"capability {capability!r} has no provider with a key (looked for {keys})"
            )
        return resolved

    def capable(self, capability: str, *, vision: bool) -> list[ProviderConfig]:
        """Chain filtered by what the capability actually needs."""
        if not vision:
            return self.chain(capability)
        return [provider for provider in self.chain(capability) if provider.vision]

    def names_for(self, capability: str, *, vision: bool = False) -> list[str]:
        """The declared order, *without* checking keys.

        The router uses this: an injected client already proves the key exists, and tests can
        exercise fallback without inventing environment variables.
        """
        names = self.capabilities.get(capability)
        if not names:
            raise ConfigError(f"no providers configured for capability {capability!r}")
        resolved: list[str] = []
        for name in names:
            provider = self.providers.get(name)
            if provider is None:
                raise ConfigError(f"capability {capability!r} references unknown provider {name!r}")
            if not vision or provider.vision:
                resolved.append(name)
        return resolved

    def provider(self, name: str) -> ProviderConfig:
        try:
            return self.providers[name]
        except KeyError as exc:
            raise ConfigError(f"unknown provider {name!r}") from exc


def _base_url_overrides() -> dict[str, str]:
    raw = os.environ.get("AI_BASE_URL_OVERRIDES", "").strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ConfigError("AI_BASE_URL_OVERRIDES must be valid JSON") from exc
    if not isinstance(parsed, dict):
        raise ConfigError("AI_BASE_URL_OVERRIDES must be a JSON object")
    return {str(key): str(value) for key, value in parsed.items()}


def _model_overrides() -> dict[str, str]:
    raw = os.environ.get("AI_MODEL_OVERRIDES", "").strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ConfigError("AI_MODEL_OVERRIDES must be valid JSON") from exc
    if not isinstance(parsed, dict):
        raise ConfigError("AI_MODEL_OVERRIDES must be a JSON object")
    return {str(key): str(value) for key, value in parsed.items()}


def load_registry(path: str | Path | None = None) -> Registry:
    """Read the TOML registry, applying environment overrides."""
    file_path = Path(path or os.environ.get("AI_PROVIDERS_FILE") or DEFAULT_PROVIDERS_FILE)
    if not file_path.is_file():
        raise ConfigError(f"provider registry not found: {file_path}")

    with file_path.open("rb") as handle:
        raw = tomllib.load(handle)

    base_overrides = _base_url_overrides()
    model_overrides = _model_overrides()

    providers: dict[str, ProviderConfig] = {}
    for name, table in (raw.get("providers") or {}).items():
        _require(table, "base_url", name)
        _require(table, "model", name)
        providers[name] = ProviderConfig(
            name=name,
            base_url=base_overrides.get(name, str(table["base_url"])),
            model=model_overrides.get(name, str(table["model"])),
            vision=bool(table.get("vision", False)),
            json_mode="schema" if table.get("json_mode") == "schema" else "object",
            thinking=table.get("thinking"),
            api_key_env=table.get("api_key_env"),
            extra_headers={str(k): str(v) for k, v in (table.get("extra_headers") or {}).items()},
        )

    capabilities = {
        str(name): tuple(str(item) for item in names)
        for name, names in (raw.get("capabilities") or {}).items()
    }
    return Registry(providers=providers, capabilities=capabilities)


def _require(table: dict[str, Any], key: str, provider: str) -> None:
    if not table.get(key):
        raise ConfigError(f"provider {provider!r} is missing {key!r}")
