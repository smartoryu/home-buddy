"""Handlers, one router per area.

``build_routers`` returns them in include order: the household/onboarding router first (its FSM
states are the most specific), then anything that reacts to free text.
"""

from __future__ import annotations

from aiogram import Router

from finance_bot.handlers import household, transactions


def build_routers() -> list[Router]:
    return [household.router, transactions.router]
