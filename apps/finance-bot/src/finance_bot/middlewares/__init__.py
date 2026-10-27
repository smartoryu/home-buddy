"""Middlewares: one session per update, member resolution, rate limiting.

Order matters and is asserted in ``dispatcher.build_dispatcher``:

1. :class:`DbSessionMiddleware` — opens the session, commits on success, rolls back on error.
2. :class:`MemberMiddleware` — resolves the Telegram account to a household member and, when the
   update needs one, stops unregistered users before a handler ever runs.
3. :class:`RateLimitMiddleware` — per-user sliding window, in memory (a restart forgives abuse,
   which is the right trade-off for a household bot).
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, TelegramObject
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from hb_db.repositories.households import get_member_by_telegram_id

#: Commands an unregistered user may run. Everything else requires a household.
ONBOARDING_COMMANDS = frozenset({"start", "join", "help", "cancel"})

ONBOARDING_HINT = (
    "Halo! Aku belum kenal kamu.\n\n"
    "• /start — buat rumah baru (jadi pemilik)\n"
    "• /join &lt;kode&gt; — gabung ke rumah yang sudah ada (minta kode 6 angka ke pemiliknya)"
)


class DbSessionMiddleware(BaseMiddleware):
    """One ``AsyncSession`` per update, committed when the handler returns."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self.session_factory = session_factory

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        async with self.session_factory() as session:
            data["session"] = session
            try:
                result = await handler(event, data)
            except Exception:
                await session.rollback()
                raise
            await session.commit()
            return result


class MemberMiddleware(BaseMiddleware):
    """Attach ``user`` and ``household``; block unregistered users from the ledger."""

    def __init__(self, *, allow_unregistered: frozenset[str] = ONBOARDING_COMMANDS) -> None:
        self.allow_unregistered = allow_unregistered

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        session: AsyncSession | None = data.get("session")
        from_user = getattr(event, "from_user", None)
        if session is None or from_user is None:
            return await handler(event, data)

        user = await get_member_by_telegram_id(session, from_user.id)
        data["user"] = user
        data["household"] = None
        if user is not None:
            from hb_db.models import Household

            data["household"] = await session.get(Household, user.household_id)
            return await handler(event, data)

        command = _command_of(event)
        if command in self.allow_unregistered:
            return await handler(event, data)

        # An active FSM state means the bot asked for this text (e.g. the household name).
        state = data.get("state")
        if state is not None and await state.get_state() is not None:
            return await handler(event, data)

        await _reply(event, ONBOARDING_HINT)
        return None


class RateLimitMiddleware(BaseMiddleware):
    """Sliding-window limit per Telegram user."""

    def __init__(self, *, max_events: int = 20, window_seconds: int = 60) -> None:
        self.max_events = max_events
        self.window = float(window_seconds)
        self._events: dict[int, deque[float]] = {}

    def allow(self, telegram_id: int, *, now: float | None = None) -> bool:
        moment = time.monotonic() if now is None else now
        bucket = self._events.setdefault(telegram_id, deque())
        while bucket and moment - bucket[0] > self.window:
            bucket.popleft()
        if len(bucket) >= self.max_events:
            return False
        bucket.append(moment)
        return True

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        from_user = getattr(event, "from_user", None)
        if from_user is not None and not self.allow(from_user.id):
            await _reply(event, "Terlalu cepat 🙂 Coba lagi sebentar lagi.")
            return None
        return await handler(event, data)


class AttemptLimiter:
    """Stricter limiter for code guessing.

    Two buckets: per user (``per_user`` per hour) and globally (``global_limit`` per hour), so a
    single attacker cannot burn the whole 6-digit space and a shared household cannot lock itself
    out either.
    """

    def __init__(
        self, *, per_user: int = 5, global_limit: int = 50, window_seconds: int = 3600
    ) -> None:
        self.per_user = per_user
        self.global_limit = global_limit
        self.window = float(window_seconds)
        self._by_user: dict[int, deque[float]] = {}
        self._global: deque[float] = deque()

    def allow(self, telegram_id: int, *, now: float | None = None) -> bool:
        moment = time.monotonic() if now is None else now
        self._trim(moment)
        user_bucket = self._by_user.setdefault(telegram_id, deque())
        while user_bucket and moment - user_bucket[0] > self.window:
            user_bucket.popleft()
        if len(user_bucket) >= self.per_user or len(self._global) >= self.global_limit:
            return False
        user_bucket.append(moment)
        self._global.append(moment)
        return True

    def _trim(self, moment: float) -> None:
        while self._global and moment - self._global[0] > self.window:
            self._global.popleft()


def _command_of(event: TelegramObject) -> str | None:
    text = getattr(event, "text", None)
    if isinstance(text, str) and text.startswith("/"):
        head = text.split(maxsplit=1)[0][1:]
        return head.split("@", 1)[0].lower()
    return None


async def _reply(event: TelegramObject, text: str) -> None:
    if isinstance(event, CallbackQuery):
        await event.answer(text, show_alert=True)
        return
    answer = getattr(event, "answer", None)
    if callable(answer):
        await answer(text)
