"""Entry point: settings, engine, dispatcher, polling.

Long polling, because a personal bot does not need a public HTTPS endpoint. The same process will
later host the monthly scheduler and a tiny localhost health endpoint (step 15).
"""

from __future__ import annotations

import asyncio
import logging
import sys
from collections.abc import Awaitable, Callable

from aiogram import Dispatcher
from aiogram.exceptions import TelegramNetworkError
from aiogram.types import BotCommand, BotCommandScopeAllGroupChats

from finance_bot.config import Settings, get_settings
from finance_bot.dispatcher import build_bot, build_dispatcher
from finance_bot.health import HealthServer, ServiceState
from finance_bot.jobs.monthly import build_scheduler, catch_up
from hb_ai.config import ConfigError, load_registry
from hb_ai.extract import router_from_registry
from hb_ai.router import Router
from hb_db.base import create_engine, create_session_factory

logger = logging.getLogger(__name__)

COMMANDS = [
    BotCommand(command="start", description="Buat / buka rumah"),
    BotCommand(command="laporan", description="Rekap bulan ini / per kategori"),
    BotCommand(command="export", description="Unduh CSV bulan ini"),
    BotCommand(command="anggaran", description="Batas belanja per kategori"),
    BotCommand(command="riwayat", description="Transaksi terakhir"),
    BotCommand(command="undo", description="Batalkan transaksi terakhir"),
    BotCommand(command="stats", description="Ringkasan cepat bulan ini"),
    BotCommand(command="kategori", description="Daftar kategori"),
    BotCommand(command="akun", description="Akun dompet / bank"),
    BotCommand(command="anggota", description="Anggota rumah"),
    BotCommand(command="invite", description="Kode undangan 6 angka"),
    BotCommand(command="join", description="Gabung ke rumah lain"),
    BotCommand(command="tagihan", description="Tagihan tetap & pengingatnya"),
    BotCommand(command="cari", description="Cari transaksi"),
    BotCommand(command="belanja", description="Daftar belanja bersama"),
    BotCommand(command="pengingat", description="Pengingat harian 20:00"),
    BotCommand(command="tahunan", description="Rekap setahun"),
    BotCommand(command="hubungkan", description="Hubungkan grup ke rumah"),
    BotCommand(command="lepas", description="Lepas grup dari rumah"),
    BotCommand(command="help", description="Daftar perintah"),
]

#: The shorter menu Telegram shows inside groups: what makes sense in a family chat.
GROUP_COMMANDS = [
    BotCommand(command="laporan", description="Rekap bulan ini / per kategori"),
    BotCommand(command="export", description="Unduh CSV bulan ini"),
    BotCommand(command="riwayat", description="Transaksi terakhir"),
    BotCommand(command="stats", description="Ringkasan cepat bulan ini"),
    BotCommand(command="tagihan", description="Tagihan tetap & pengingatnya"),
    BotCommand(command="cari", description="Cari transaksi"),
    BotCommand(command="belanja", description="Daftar belanja bersama"),
    BotCommand(command="pengingat", description="Pengingat harian 20:00"),
    BotCommand(command="tahunan", description="Rekap setahun"),
    BotCommand(command="hubungkan", description="Hubungkan grup ini ke rumah"),
    BotCommand(command="lepas", description="Lepas grup ini dari rumah"),
    BotCommand(command="help", description="Daftar perintah"),
]


def configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-7s %(name)s — %(message)s",
        stream=sys.stdout,
    )
    logging.getLogger("aiogram.event").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)


async def _retry_telegram(
    action: Callable[[], Awaitable[object]],
    *,
    label: str,
    attempts: int = 6,
    base_delay: float = 1.5,
) -> object:
    """Retry a Telegram call through network blips instead of killing the process.

    A single ``Connection reset by peer`` used to take the whole bot down, which is a poor trade
    for a household tool that is expected to be always-on. After the last attempt the error is
    raised, because a bot that cannot reach Telegram really should exit and be restarted by
    Docker/systemd — but six backoff attempts ride out the usual 30-60 second hiccup.
    """
    for attempt in range(1, attempts + 1):
        try:
            return await action()
        except TelegramNetworkError as exc:
            if attempt == attempts:
                raise
            delay = base_delay * (2 ** (attempt - 1))
            logger.warning(
                "%s failed (%s), retry %s/%s in %.1fs",
                label,
                exc.__class__.__name__,
                attempt,
                attempts - 1,
                delay,
            )
            await asyncio.sleep(delay)
    raise AssertionError("unreachable")  # pragma: no cover


async def serve(settings: Settings) -> None:
    engine = create_engine(settings.database_url)
    session_factory = create_session_factory(engine)
    bot = build_bot(settings)
    dispatcher = build_dispatcher(settings, session_factory, bot=bot)

    ai_router = _try_build_ai_router(settings, dispatcher)
    if ai_router is None:
        logger.warning("no AI provider configured — receipts and text will need manual entry")

    state = ServiceState()
    scheduler = None
    health = HealthServer(session_factory, port=settings.health_port, state=state)
    await health.start()
    try:
        me = await _retry_telegram(bot.get_me, label="getMe")
        state.telegram_ready = True
        logger.info("polling as @%s (%s)", me.username, me.id)  # type: ignore[attr-defined]

        try:
            await _retry_telegram(
                lambda: bot.set_my_commands(COMMANDS), label="setMyCommands", attempts=3
            )
        except TelegramNetworkError:
            logger.warning("could not publish the command menu; polling anyway")
        try:
            await _retry_telegram(
                lambda: bot.set_my_commands(GROUP_COMMANDS, scope=BotCommandScopeAllGroupChats()),
                label="setMyCommands(group)",
                attempts=3,
            )
        except TelegramNetworkError:
            logger.warning("could not publish the group command menu; polling anyway")

        scheduler = build_scheduler(bot, session_factory, settings)
        scheduler.start()
        logger.info("monthly report scheduled: day 1 at %02d:00 %s", 9, settings.default_timezone)

        # A restart on the 1st (or the 2nd) still delivers last month's report.
        try:
            sent = await catch_up(bot, session_factory, settings)
            if sent:
                logger.info("catch-up delivered %s report(s)", sent)
        except Exception:
            logger.warning("catch-up failed", exc_info=True)

        await dispatcher.start_polling(bot, allowed_updates=dispatcher.resolve_used_update_types())
    finally:
        if scheduler is not None:
            scheduler.shutdown(wait=False)
        await health.stop()
        await bot.session.close()
        await engine.dispose()


def _try_build_ai_router(settings: Settings, dispatcher: Dispatcher) -> Router | None:
    """A missing key must not stop the bot: manual entry still works."""
    try:
        registry = load_registry(settings.providers_file)
        ai_router = router_from_registry(registry)
    except ConfigError as exc:
        logger.warning("AI disabled: %s", exc)
        return None

    dispatcher["ai_router"] = ai_router
    return ai_router


def run() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    try:
        asyncio.run(serve(settings))
    except KeyboardInterrupt:  # pragma: no cover - operator convenience
        logger.info("stopped")


if __name__ == "__main__":
    run()
