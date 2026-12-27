"""Settings: environment plumbing and the guards that stop a half-configured bot."""

from __future__ import annotations

from pathlib import Path

import pytest

from finance_bot.config import Settings


def test_defaults_are_the_local_stack(monkeypatch: pytest.MonkeyPatch) -> None:
    # CI (and a shell with a real .env loaded) export DATABASE_URL; this test is about the
    # built-in defaults, so it must not inherit one.
    monkeypatch.delenv("DATABASE_URL", raising=False)
    settings = Settings(telegram_bot_token="", _env_file=None)

    assert "5433" in settings.database_url
    assert settings.default_timezone == "Asia/Jakarta"
    assert settings.default_currency == "IDR"
    assert settings.admin_ids == set()


def test_admin_ids_are_parsed_and_trimmed() -> None:
    settings = Settings(telegram_admin_ids=" 111, 222 ,333,")
    assert settings.admin_ids == {111, 222, 333}


def test_token_is_never_silently_missing() -> None:
    with pytest.raises(RuntimeError, match="TELEGRAM_BOT_TOKEN is empty"):
        Settings(telegram_bot_token="").require_token()


def test_provider_file_resolves_to_an_absolute_path() -> None:
    settings = Settings()
    assert Path(settings.providers_file).is_absolute()


def test_env_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    monkeypatch.setenv("RATE_LIMIT_EVENTS", "5")
    settings = Settings()

    assert settings.require_token() == "123:abc"
    assert settings.rate_limit_events == 5
