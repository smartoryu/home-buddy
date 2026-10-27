"""Entry point: settings, engine, dispatcher, polling.

Long polling, because a personal bot does not need a public HTTPS endpoint. The same process will
later host the monthly scheduler and a tiny localhost health endpoint (step 15).
"""

from __future__ import annotations

import asyncio
import logging
import sys

from aiogram import Dispatcher
from aiogram.types import BotCommand

from finance_bot.config import Settings, get_settings
from finance_bot.dispatcher import build_bot, build_dispatcher
from finance_bot.health import HealthServer
from finance_bot.jobs.monthly import build_scheduler, catch_up
from hb_ai.config import ConfigError, load_registry
from hb_ai.extract import router_from_registry
from hb_ai.router import Router
from hb_db.base import create_engine, create_session_factory

logger = logging.getLogger(__name__)

COMMANDS = [
    BotCommand(command="start", description="Buat / buka rumah"),
    BotCommand(command="laporan", description="Rekap bulan ini"),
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


async def serve(settings: Settings) -> None:
    engine = create_engine(settings.database_url)
    session_factory = create_session_factory(engine)
    bot = build_bot(settings)
    dispatcher = build_dispatcher(settings, session_factory, bot=bot)

    ai_router = _try_build_ai_router(settings, dispatcher)
    if ai_router is None:
        logger.warning("no AI provider configured — receipts and text will need manual entry")

    scheduler = None
    health = HealthServer(session_factory, port=settings.health_port)
    await health.start()
    try:
        me = await bot.get_me()
        logger.info("polling as @%s (%s)", me.username, me.id)
        await bot.set_my_commands(COMMANDS)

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
