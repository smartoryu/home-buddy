"""Capability routing with fallback and a single repair retry.

The failure modes this exists for, in order of how often they happen:

1. the model returns prose around the JSON → parse failure → one repair turn
2. the model returns JSON that fails validation → one repair turn with the error text
3. the model returns **empty content** (documented DeepSeek quirk) → retry, then fall back
4. the provider times out or 5xx → next provider in the chain
5. no provider has a key → :class:`NoProviderAvailable`, and the bot degrades to manual entry

Every attempt is reported back so the caller can write it into ``extractions``.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, ValidationError

from hb_ai.client import ChatClient, Completion
from hb_ai.config import Registry

MAX_TOKENS = 1500


class AIError(Exception):
    """Base class for everything the AI layer raises."""


class NoProviderAvailable(AIError):
    """No configured provider has a key (or none supports the capability)."""


class ExtractionFailed(AIError):
    """Every provider in the chain failed. Carries the attempts for the audit log."""

    def __init__(self, attempts: list[Attempt]) -> None:
        self.attempts = attempts
        detail = "; ".join(f"{a.provider}:{a.model} → {a.error}" for a in attempts) or "no attempts"
        super().__init__(f"all providers failed ({detail})")


@dataclass(slots=True)
class Attempt:
    provider: str
    model: str
    ok: bool
    error: str | None = None
    latency_ms: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    repaired: bool = False
    raw_response: dict[str, Any] | None = None


@dataclass(slots=True)
class Extraction[T: BaseModel]:
    """A validated object plus everything needed to audit how it was obtained."""

    data: T
    provider: str
    model: str
    attempts: list[Attempt] = field(default_factory=list)
    tokens_in: int = 0
    tokens_out: int = 0
    latency_ms: int = 0

    @property
    def repaired(self) -> bool:
        return any(attempt.repaired for attempt in self.attempts)

    @property
    def fell_back_from(self) -> str | None:
        failed = [attempt.provider for attempt in self.attempts if not attempt.ok]
        return failed[0] if failed else None

    @property
    def signature(self) -> str:
        """``provider:model`` — what the draft records as ``extracted_by``."""
        return f"{self.provider}:{self.model}"


@runtime_checkable
class Runner(Protocol):
    """The one thing the extraction layer needs, so tests can pass a stub."""

    async def run[T: BaseModel](
        self,
        *,
        capability: str,
        schema: type[T],
        messages: list[dict[str, Any]],
        vision: bool = False,
        max_tokens: int = MAX_TOKENS,
    ) -> Extraction[T]: ...


class Router:
    """Runs a capability against the provider chain until something validates."""

    def __init__(
        self,
        registry: Registry,
        clients: dict[str, ChatClient],
        *,
        repair_turns: int = 1,
    ) -> None:
        self.registry = registry
        self.clients = clients
        self.repair_turns = repair_turns

    def _chain(self, capability: str, *, vision: bool) -> list[ChatClient]:
        names = self.registry.names_for(capability, vision=vision)
        clients = [self.clients[name] for name in names if name in self.clients]
        if not clients:
            keys = ", ".join(self.registry.providers[name].key_env for name in names)
            raise NoProviderAvailable(
                f"no client for capability {capability!r} — set one of {keys}"
            )
        return clients

    async def run[T: BaseModel](
        self,
        *,
        capability: str,
        schema: type[T],
        messages: list[dict[str, Any]],
        vision: bool = False,
        max_tokens: int = MAX_TOKENS,
    ) -> Extraction[T]:
        clients = self._chain(capability, vision=vision)
        attempts: list[Attempt] = []

        for client in clients:
            provider = client.provider
            payload = messages
            started = time.monotonic()
            last_error: str | None = None

            for turn in range(self.repair_turns + 1):
                try:
                    completion = await client.complete(
                        messages=payload, json_mode=True, max_tokens=max_tokens
                    )
                except Exception as exc:
                    attempts.append(
                        Attempt(
                            provider=provider.name,
                            model=provider.model,
                            ok=False,
                            error=f"{type(exc).__name__}: {exc}"[:300],
                            latency_ms=_ms(started),
                        )
                    )
                    last_error = str(exc)
                    break  # a broken transport will not be fixed by a repair prompt

                parsed, error = _validate(completion.content, schema)
                if parsed is not None:
                    attempts.append(
                        Attempt(
                            provider=provider.name,
                            model=provider.model,
                            ok=True,
                            latency_ms=_ms(started),
                            tokens_in=completion.tokens_in,
                            tokens_out=completion.tokens_out,
                            repaired=turn > 0,
                            raw_response=completion.raw,
                        )
                    )
                    return Extraction(
                        data=parsed,
                        provider=provider.name,
                        model=provider.model,
                        attempts=attempts,
                        tokens_in=sum(a.tokens_in for a in attempts),
                        tokens_out=sum(a.tokens_out for a in attempts),
                        latency_ms=_ms(started),
                    )

                last_error = error
                attempts.append(
                    Attempt(
                        provider=provider.name,
                        model=provider.model,
                        ok=False,
                        error=error,
                        latency_ms=_ms(started),
                        tokens_in=completion.tokens_in,
                        tokens_out=completion.tokens_out,
                        repaired=turn > 0,
                        raw_response=completion.raw,
                    )
                )
                if turn >= self.repair_turns:
                    break
                payload = _repair_messages(messages, completion.content, error or "invalid output")

            _ = last_error  # kept for readability of the loop above

        raise ExtractionFailed(attempts)


def _ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


def _validate[T: BaseModel](content: str, schema: type[T]) -> tuple[T | None, str | None]:
    """Parse and validate, returning ``(model, error)`` — never raising."""
    text = (content or "").strip()
    if not text:
        return None, "empty response"
    try:
        data = json.loads(_strip_fences(text))
    except json.JSONDecodeError as exc:
        return None, f"invalid JSON: {exc.msg} at position {exc.pos}"

    try:
        return schema.model_validate(data), None
    except ValidationError as exc:
        first = exc.errors()[0]
        location = ".".join(str(part) for part in first.get("loc", ())) or "root"
        return None, f"schema error at {location}: {first.get('msg', 'invalid')}"


def _strip_fences(text: str) -> str:
    """Models like to wrap JSON in ```json fences even when asked not to."""
    if text.startswith("```"):
        body = text.split("\n", 1)[1] if "\n" in text else ""
        if body.endswith("```"):
            body = body[: body.rfind("```")]
        return body.strip() or text
    return text


def _repair_messages(
    original: list[dict[str, Any]], bad_content: str, error: str
) -> list[dict[str, Any]]:
    """Append the failed answer and the error, then ask again in JSON."""
    repaired = list(original)
    repaired.append({"role": "assistant", "content": (bad_content or "")[:4000]})
    repaired.append(
        {
            "role": "user",
            "content": (
                f"That response was rejected: {error}. "
                "Return only a single valid JSON object that matches the schema. "
                "No prose, no markdown fences."
            ),
        }
    )
    return repaired


def completion_text(completion: Completion) -> str:
    return completion.content
