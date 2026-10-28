"""Startup resilience: a network blip must not kill the bot."""

from __future__ import annotations

from typing import Any

import pytest
from aiogram.exceptions import TelegramNetworkError, TelegramUnauthorizedError

from finance_bot.main import _retry_telegram


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    async def instant(_delay: float) -> None:
        return None

    monkeypatch.setattr("finance_bot.main.asyncio.sleep", instant)


def network_error() -> TelegramNetworkError:
    return TelegramNetworkError(method="getMe", message="Connection reset by peer")


async def test_succeeds_after_a_transient_failure() -> None:
    calls = {"n": 0}

    async def flaky() -> str:
        calls["n"] += 1
        if calls["n"] < 3:
            raise network_error()
        return "ok"

    assert await _retry_telegram(flaky, label="getMe") == "ok"
    assert calls["n"] == 3


async def test_gives_up_after_the_last_attempt() -> None:
    calls = {"n": 0}

    async def always() -> Any:
        calls["n"] += 1
        raise network_error()

    with pytest.raises(TelegramNetworkError):
        await _retry_telegram(always, label="getMe", attempts=3)
    assert calls["n"] == 3


async def test_does_not_retry_a_bad_token() -> None:
    calls = {"n": 0}

    async def unauthorized() -> Any:
        calls["n"] += 1
        raise TelegramUnauthorizedError(method="getMe", message="Unauthorized")

    with pytest.raises(TelegramUnauthorizedError):
        await _retry_telegram(unauthorized, label="getMe")
    assert calls["n"] == 1  # a wrong token will still be wrong after six tries
