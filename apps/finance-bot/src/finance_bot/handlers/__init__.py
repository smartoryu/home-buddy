"""Handlers, one router per area.

``build_routers`` returns them in include order: the household/onboarding router first (its FSM
states are the most specific), then anything that reacts to free text.
"""

from __future__ import annotations

from aiogram import Router

from finance_bot.handlers import (
    bills,
    corrections,
    editing,
    finance,
    household,
    reports,
    search,
    shopping,
    transactions,
    yearly,
)


def build_routers() -> list[Router]:
    # Household first: its FSM states must win over the free-text expense handler.
    return [
        household.router,
        corrections.router,
        bills.router,
        editing.router,
        reports.router,
        yearly.router,
        finance.router,
        search.router,
        shopping.router,
        transactions.router,
    ]
