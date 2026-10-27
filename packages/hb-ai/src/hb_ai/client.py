"""The transport: one OpenAI-compatible call, adapted behind a tiny protocol.

Tests never touch the network: they inject a fake that implements :class:`ChatClient`. The real
implementation is ~40 lines of ``openai.AsyncOpenAI``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from openai import AsyncOpenAI

from hb_ai.config import ProviderConfig, Registry


@dataclass(frozen=True, slots=True)
class Completion:
    content: str
    tokens_in: int = 0
    tokens_out: int = 0
    raw: dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class ChatClient(Protocol):
    """What the router needs. Deliberately smaller than the SDK."""

    provider: ProviderConfig

    async def complete(
        self,
        *,
        messages: list[dict[str, Any]],
        json_mode: bool,
        max_tokens: int,
        temperature: float = 0.0,
    ) -> Completion: ...


class OpenAICompatClient:
    """An ``AsyncOpenAI`` pointed at any compatible endpoint (DeepSeek, Gemini, OpenRouter…)."""

    def __init__(
        self,
        provider: ProviderConfig,
        *,
        api_key: str | None = None,
        timeout: float = 90.0,
    ) -> None:
        self.provider = provider
        self._client = AsyncOpenAI(
            api_key=api_key or provider.api_key() or "not-needed",
            base_url=provider.base_url,
            timeout=timeout,
            max_retries=0,  # the router owns retries and fallbacks
            default_headers=provider.extra_headers or None,
        )

    async def complete(
        self,
        *,
        messages: list[dict[str, Any]],
        json_mode: bool,
        max_tokens: int,
        temperature: float = 0.0,
    ) -> Completion:
        kwargs: dict[str, Any] = {
            "model": self.provider.model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        if json_mode:
            # json_object travels everywhere; json_schema only where a provider honours it.
            if self.provider.json_mode == "schema":
                kwargs["response_format"] = {"type": "json_object"}
            else:
                kwargs["response_format"] = {"type": "json_object"}

        extra_body: dict[str, Any] = {}
        if self.provider.thinking == "disabled":
            # DeepSeek defaults to thinking mode; extraction does not need it.
            extra_body["thinking"] = {"type": "disabled"}
        if extra_body:
            kwargs["extra_body"] = extra_body

        response = await self._client.chat.completions.create(**kwargs)
        choice = response.choices[0] if response.choices else None
        content = (choice.message.content or "") if choice else ""
        usage = getattr(response, "usage", None)
        return Completion(
            content=content,
            tokens_in=int(getattr(usage, "prompt_tokens", 0) or 0),
            tokens_out=int(getattr(usage, "completion_tokens", 0) or 0),
            raw=_as_dict(response),
        )

    async def close(self) -> None:
        await self._client.close()


def build_clients(registry: Registry) -> dict[str, ChatClient]:
    """One client per provider that actually has a key."""
    return {
        name: OpenAICompatClient(provider)
        for name, provider in registry.providers.items()
        if provider.enabled()
    }


def _as_dict(response: Any) -> dict[str, Any]:
    model_dump = getattr(response, "model_dump", None)
    if callable(model_dump):
        try:
            return dict(model_dump())
        except Exception:  # pragma: no cover - defensive against SDK changes
            return {}
    return {}
