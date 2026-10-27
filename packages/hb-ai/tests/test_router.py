"""Routing, fallback and the repair turn — with no network involved."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import BaseModel, Field

from hb_ai.client import Completion
from hb_ai.config import ProviderConfig, Registry
from hb_ai.router import ExtractionFailed, NoProviderAvailable, Router


class Tx(BaseModel):
    amount: int = Field(gt=0)
    merchant: str | None = None


def provider(name: str, *, vision: bool = True) -> ProviderConfig:
    return ProviderConfig(
        name=name, base_url="https://example.invalid", model=f"{name}-1", vision=vision
    )


class FakeClient:
    """Scripted responses: a Completion, an Exception, or a callable."""

    def __init__(self, name: str, script: list[object], *, vision: bool = True) -> None:
        self.provider = provider(name, vision=vision)
        self.script = list(script)
        self.calls: list[list[dict[str, Any]]] = []

    async def complete(
        self,
        *,
        messages: list[dict[str, Any]],
        json_mode: bool,
        max_tokens: int,
        temperature: float = 0.0,
    ) -> Completion:
        self.calls.append(messages)
        item = self.script.pop(0) if self.script else RuntimeError("script exhausted")
        if isinstance(item, Exception):
            raise item
        if callable(item):
            return item(messages)  # type: ignore[no-any-return]
        return item  # type: ignore[return-value]


def registry(*providers: ProviderConfig) -> Registry:
    return Registry(
        providers={p.name: p for p in providers},
        capabilities={"text.parse": tuple(p.name for p in providers)},
    )


def router_for(*clients: FakeClient) -> Router:
    return Router(registry(*[c.provider for c in clients]), {c.provider.name: c for c in clients})


GOOD = Completion(content='{"amount": 45000, "merchant": "Sate"}', tokens_in=10, tokens_out=5)


async def test_first_provider_wins() -> None:
    primary = FakeClient("primary", [GOOD])
    backup = FakeClient("backup", [GOOD])
    result = await router_for(primary, backup).run(
        capability="text.parse", schema=Tx, messages=[{"role": "user", "content": "x"}]
    )

    assert result.data.amount == 45_000
    assert result.provider == "primary"
    assert result.fell_back_from is None
    assert backup.calls == []


async def test_invalid_json_triggers_one_repair_turn() -> None:
    client = FakeClient("primary", [Completion(content="sure! here you go"), GOOD])
    result = await router_for(client).run(
        capability="text.parse", schema=Tx, messages=[{"role": "user", "content": "x"}]
    )

    assert result.repaired
    assert len(client.calls) == 2
    # The repair turn shows the model its own answer plus the error.
    repair = client.calls[1]
    assert repair[-2]["role"] == "assistant"
    assert "rejected" in repair[-1]["content"]


async def test_empty_content_is_retried_not_accepted() -> None:
    client = FakeClient("primary", [Completion(content=""), GOOD])
    result = await router_for(client).run(
        capability="text.parse", schema=Tx, messages=[{"role": "user", "content": "x"}]
    )

    assert result.data.amount == 45_000
    assert result.attempts[0].error == "empty response"


async def test_schema_error_then_fallback_to_next_provider() -> None:
    primary = FakeClient("primary", [Completion(content='{"amount": 0}'), Completion(content="{}")])
    backup = FakeClient("backup", [GOOD])

    result = await router_for(primary, backup).run(
        capability="text.parse", schema=Tx, messages=[{"role": "user", "content": "x"}]
    )

    assert result.provider == "backup"
    assert result.fell_back_from == "primary"
    assert "schema error at amount" in (result.attempts[0].error or "")


async def test_transport_error_skips_straight_to_the_next_provider() -> None:
    primary = FakeClient("primary", [TimeoutError("deadline")])
    backup = FakeClient("backup", [GOOD])

    result = await router_for(primary, backup).run(
        capability="text.parse", schema=Tx, messages=[{"role": "user", "content": "x"}]
    )

    assert result.provider == "backup"
    assert "TimeoutError" in (result.attempts[0].error or "")
    # No repair prompt after a transport failure — it would fail the same way.
    assert len(primary.calls) == 1


async def test_everything_failing_is_an_explicit_error() -> None:
    primary = FakeClient("primary", [RuntimeError("500"), RuntimeError("500")])
    with pytest.raises(ExtractionFailed) as excinfo:
        await router_for(primary).run(
            capability="text.parse", schema=Tx, messages=[{"role": "user", "content": "x"}]
        )
    assert "all providers failed" in str(excinfo.value)
    assert excinfo.value.attempts


async def test_no_key_configured_is_reported_before_any_call() -> None:
    declared = Registry(
        providers={"nobody": provider("nobody")},
        capabilities={"text.parse": ("nobody",)},
    )
    with pytest.raises(NoProviderAvailable, match="NOBODY_API_KEY"):
        await Router(declared, {}).run(capability="text.parse", schema=Tx, messages=[])


async def test_code_fences_are_tolerated() -> None:
    fenced = Completion(content='```json\n{"amount": 1000}\n```')
    result = await router_for(FakeClient("primary", [fenced])).run(
        capability="text.parse", schema=Tx, messages=[]
    )
    assert result.data.amount == 1000
