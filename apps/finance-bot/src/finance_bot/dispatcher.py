"""Dispatcher wiring.

One place that decides the middleware order and which routers exist, so the entry point, the
smoke test and the tests all build the same bot.
"""

from __future__ import annotations

import logging
from typing import Any

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import ErrorEvent
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from finance_bot.config import Settings
from finance_bot.handlers import build_routers
from finance_bot.middlewares import (
    AttemptLimiter,
    DbSessionMiddleware,
    MemberMiddleware,
    RateLimitMiddleware,
)

logger = logging.getLogger(__name__)


def build_bot(settings: Settings) -> Bot:
    return Bot(
        token=settings.require_token(),
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )


def build_dispatcher(
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    *,
    ai_router: Any | None = None,
    bot: Bot | None = None,
) -> Dispatcher:
    dispatcher = Dispatcher(storage=MemoryStorage())

    # Injected into every handler that asks for them by name.
    dispatcher["settings"] = settings
    dispatcher["ai_router"] = ai_router
    dispatcher["limiter"] = AttemptLimiter(
        per_user=settings.join_attempts_per_hour,
        global_limit=settings.join_attempts_global_per_hour,
    )
    dispatcher["bot_instance"] = bot

    # Session for every update, including callback queries and errors.
    dispatcher.update.outer_middleware(DbSessionMiddleware(session_factory))

    # Membership needs the FSM state (onboarding writes text, not commands), so these run as
    # inner middlewares — after aiogram's FSM middleware has put `state` into `data`.
    membership = MemberMiddleware()
    rate_limit = RateLimitMiddleware(
        max_events=settings.rate_limit_events,
        window_seconds=settings.rate_limit_window_seconds,
    )
    for observer in (dispatcher.message, dispatcher.callback_query):
        observer.middleware(membership)
        observer.middleware(rate_limit)

    for router in build_routers():
        dispatcher.include_router(router)

    dispatcher.errors.register(_on_error)
    return dispatcher


async def _on_error(event: ErrorEvent) -> bool:
    """Reply in Indonesian, log the traceback, never leak internals to the chat."""
    logger.exception("update failed: %s", event.exception, exc_info=event.exception)
    update = event.update
    message = update.message or (update.callback_query.message if update.callback_query else None)
    if message is not None:
        try:
            await message.answer(
                "⚠️ Ada yang salah di sisiku. Coba lagi sebentar lagi.\n"
                "Kalau terus terjadi, cek log bot."
            )
        except Exception:  # pragma: no cover - the reply itself failing is not actionable
            logger.warning("could not send the error reply", exc_info=True)
    return True
