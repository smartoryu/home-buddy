"""Configuration, from environment or ``.env``.

Everything the bot needs is read once at startup and handed around explicitly — no module-level
globals, so tests can build a ``Settings`` with different values.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from hb_core import DEFAULT_CURRENCY, DEFAULT_TIMEZONE
from hb_db.base import DEFAULT_DATABASE_URL

REPO_ROOT = Path(__file__).resolve().parents[4]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", "../../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    telegram_bot_token: str = ""
    #: Optional extra gate on /start; empty means anyone may create a household.
    telegram_admin_ids: str = ""

    database_url: str = DEFAULT_DATABASE_URL

    ai_providers_file: str = str(REPO_ROOT / "packages/hb-ai/providers.toml")

    default_timezone: str = DEFAULT_TIMEZONE
    default_currency: str = DEFAULT_CURRENCY

    quickchart_url: str = "https://quickchart.io/chart"
    health_port: int = 8080

    log_level: str = "INFO"

    #: Rate limiting, per Telegram user.
    rate_limit_events: int = 20
    rate_limit_window_seconds: int = 60
    #: /join attempts, per Telegram user and globally per hour (6-digit space is small).
    join_attempts_per_hour: int = 5
    join_attempts_global_per_hour: int = 50

    max_receipt_bytes: int = Field(default=20 * 1024 * 1024, gt=0)

    @field_validator("ai_providers_file")
    @classmethod
    def _resolve_provider_file(cls, value: str) -> str:
        """A relative path in `.env` means "relative to the repo", not to the current directory."""
        path = Path(value)
        return str(path if path.is_absolute() else REPO_ROOT / path)

    @field_validator("telegram_bot_token")
    @classmethod
    def _token_present(cls, value: str) -> str:
        return value.strip()

    @property
    def admin_ids(self) -> set[int]:
        return {int(part) for part in self.telegram_admin_ids.replace(" ", "").split(",") if part}

    @property
    def providers_file(self) -> Path:
        return Path(self.ai_providers_file)

    def require_token(self) -> str:
        if not self.telegram_bot_token:
            raise RuntimeError(
                "TELEGRAM_BOT_TOKEN is empty — see docs/setup-telegram.md for how to get one."
            )
        return self.telegram_bot_token


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
