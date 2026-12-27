"""The health endpoint: 200 when the database answers, 503 when it does not."""

from __future__ import annotations

import json
import time
from typing import Any

from finance_bot import __version__
from finance_bot.health import ServiceState, build_handler, database_check


class FakeRequest:
    """Enough of ``web.Request`` for the handler."""


async def call(**kwargs: Any) -> tuple[int, dict[str, Any]]:
    handler = build_handler(**kwargs)
    response = await handler(FakeRequest())  # type: ignore[arg-type]
    return int(response.status), json.loads(response.text or "{}")


async def test_healthy() -> None:
    async def ok() -> bool:
        return True

    status, body = await call(database_ok=ok, started_at=time.monotonic())

    assert status == 200
    assert body["status"] == "ok"
    assert body["database"] is True
    assert body["telegram"] is True  # no state object means "not tracked, assume fine"
    assert body["version"] == __version__
    assert body["uptime_seconds"] >= 0


async def test_degraded_until_telegram_is_reachable() -> None:
    async def ok() -> bool:
        return True

    state = ServiceState(telegram_ready=False)
    status, body = await call(database_ok=ok, started_at=time.monotonic(), state=state)
    assert status == 503
    assert body["database"] is True and body["telegram"] is False
    assert body["status"] == "degraded"

    state.telegram_ready = True
    status, body = await call(database_ok=ok, started_at=time.monotonic(), state=state)
    assert status == 200 and body["telegram"] is True


async def test_degraded_when_the_database_is_down() -> None:
    async def boom() -> bool:
        raise RuntimeError("connection refused")

    status, body = await call(database_ok=boom, started_at=time.monotonic())

    assert status == 503
    assert body["status"] == "degraded"
    assert body["database"] is False


def test_app_registers_both_paths() -> None:
    from finance_bot.health import make_app

    async def ok() -> bool:
        return True

    app = make_app(database_ok=ok, started_at=time.monotonic())
    registered = {route.resource.canonical for route in app.router.routes()}
    assert {"/healthz", "/"} <= registered


async def test_database_check_uses_the_session_factory(session) -> None:  # type: ignore[no-untyped-def]
    class Factory:
        def __call__(self) -> Any:
            class Ctx:
                async def __aenter__(self_inner) -> Any:
                    return session

                async def __aexit__(self_inner, *_: object) -> None:
                    return None

            return Ctx()

    check = database_check(Factory())  # type: ignore[arg-type]
    assert await check() is True
