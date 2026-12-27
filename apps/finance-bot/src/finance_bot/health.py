"""A tiny health endpoint, for Docker, Gatus and the deploy script.

Bound to ``127.0.0.1`` by default: inside the compose network Gatus reaches it by service name,
and from the host it is reachable only through the container's own loopback — never the internet.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from aiohttp import web
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from finance_bot import __version__

logger = logging.getLogger(__name__)

HealthCheck = Callable[[], Awaitable[bool]]
Handler = Callable[[web.Request], Awaitable[web.Response]]


@dataclass(slots=True)
class ServiceState:
    """Facts the health endpoint reports that are not a database query.

    ``telegram_ready`` becomes true only after ``getMe`` succeeds: a bot that cannot reach
    Telegram is up but useless, and a deploy gate should treat it as unhealthy.
    """

    telegram_ready: bool = False


def build_handler(
    *,
    database_ok: HealthCheck,
    started_at: float,
    version: str = __version__,
    state: ServiceState | None = None,
) -> Handler:
    """The handler itself — exported so tests do not need a running server."""

    async def healthz(_request: web.Request) -> web.Response:
        try:
            ok = await database_ok()
        except Exception:
            logger.warning("health check raised", exc_info=True)
            ok = False

        telegram = state.telegram_ready if state is not None else True
        healthy = ok and telegram
        payload: dict[str, Any] = {
            "status": "ok" if healthy else "degraded",
            "database": ok,
            "telegram": telegram,
            "uptime_seconds": round(time.monotonic() - started_at, 1),
            "version": version,
        }
        return web.json_response(payload, status=200 if healthy else 503)

    return healthz


def make_app(
    *,
    database_ok: HealthCheck,
    started_at: float,
    version: str = __version__,
    state: ServiceState | None = None,
) -> web.Application:
    app = web.Application()
    handler = build_handler(
        database_ok=database_ok, started_at=started_at, version=version, state=state
    )
    app.router.add_get("/healthz", handler)
    app.router.add_get("/", handler)
    return app


def database_check(session_factory: async_sessionmaker[AsyncSession]) -> HealthCheck:
    async def check() -> bool:
        async with session_factory() as session:
            result = await session.execute(text("select 1"))
            return bool(result.scalar_one() == 1)

    return check


class HealthServer:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        port: int,
        host: str = "127.0.0.1",
        version: str = __version__,
        state: ServiceState | None = None,
    ) -> None:
        self._app = make_app(
            database_ok=database_check(session_factory),
            started_at=time.monotonic(),
            version=version,
            state=state,
        )
        self._port = port
        self._host = host
        self._runner: web.AppRunner | None = None

    async def start(self) -> None:
        self._runner = web.AppRunner(self._app, access_log=None)
        await self._runner.setup()
        site = web.TCPSite(self._runner, self._host, self._port)
        await site.start()
        logger.info("health endpoint on http://%s:%s/healthz", self._host, self._port)

    async def stop(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None
