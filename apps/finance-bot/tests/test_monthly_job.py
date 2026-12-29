"""The monthly job: exactly once, catch-up after downtime, and the cron itself.

Unlike the other bot tests these *commit* for real (that is the behaviour under test), so they
run against their own truncated schema rather than the rollback-per-test fixture.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import pytest_asyncio
from aiogram.exceptions import TelegramAPIError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from finance_bot.config import Settings
from finance_bot.jobs import monthly
from finance_bot.services import reporting
from hb_core import MonthPeriod
from hb_db.base import create_session_factory
from hb_db.models import ALL_TABLES
from hb_db.repositories import drafts as drafts_repo
from hb_db.repositories.households import bootstrap_household

JAKARTA = ZoneInfo("Asia/Jakarta")
PERIOD = MonthPeriod(2026, 10)
FIRST_OF_NOVEMBER = datetime(2026, 11, 1, 9, 0, tzinfo=JAKARTA)

TABLES = ", ".join(model.__tablename__ for model in ALL_TABLES)  # type: ignore[attr-defined]


class FakeBot:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.messages: list[tuple[int, str]] = []
        self.photos: list[tuple[int, str]] = []
        self.documents: list[tuple[int, str]] = []

    async def send_message(self, chat_id: int, text: str, **_: Any) -> None:
        if self.fail:
            raise TelegramAPIError(method="sendMessage", message="chat not found")
        self.messages.append((chat_id, text))

    async def send_photo(self, chat_id: int, photo: Any, **kwargs: Any) -> None:
        self.photos.append((chat_id, kwargs.get("caption", "")))

    async def send_document(self, chat_id: int, document: Any, **kwargs: Any) -> None:
        self.documents.append((chat_id, kwargs.get("caption", "")))


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    async def no_chart(*_: Any, **__: Any) -> None:
        return None

    monkeypatch.setattr(reporting, "fetch_chart", no_chart)


def settings() -> Settings:
    return Settings(telegram_bot_token="1:x", quickchart_url="https://quickchart.io/chart")


async def _truncate(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {TABLES} CASCADE"))


@pytest_asyncio.fixture
async def job_env(engine: AsyncEngine) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    await _truncate(engine)
    factory = create_session_factory(engine)
    yield factory
    await _truncate(engine)


async def seed_household(
    factory: async_sessionmaker[AsyncSession], *, telegram_id: int = 555000111
) -> tuple[Any, Any]:
    async with factory() as session:
        household, owner = await bootstrap_household(
            session,
            telegram_id=telegram_id,
            display_name="Ayu",
            username="ayu",
            household_name="Rumah Ayu",
        )
        await session.commit()
        return household, owner


async def test_previous_period_handles_month_and_year_boundaries() -> None:
    assert monthly.previous_period(FIRST_OF_NOVEMBER, "Asia/Jakarta") == MonthPeriod(2026, 10)
    assert monthly.previous_period(
        datetime(2027, 1, 1, 9, tzinfo=JAKARTA), "Asia/Jakarta"
    ) == MonthPeriod(2026, 12)
    # 16:59Z on 31 October is still October in Jakarta; one minute later it is November, and the
    # "previous month" becomes October. The boundary is resolved locally, not in UTC.
    assert monthly.previous_period(
        datetime(2026, 10, 31, 16, 59, tzinfo=ZoneInfo("UTC")), "Asia/Jakarta"
    ) == MonthPeriod(2026, 9)
    assert monthly.previous_period(
        datetime(2026, 10, 31, 17, 1, tzinfo=ZoneInfo("UTC")), "Asia/Jakarta"
    ) == MonthPeriod(2026, 10)


async def test_report_is_sent_once(job_env: async_sessionmaker[AsyncSession]) -> None:
    _household, owner = await seed_household(job_env)
    bot = FakeBot()

    assert await monthly.run_monthly(bot, job_env, settings(), now=FIRST_OF_NOVEMBER) == 1
    assert len(bot.messages) == 1
    assert bot.messages[0][0] == owner.telegram_id
    assert "Laporan bulan lalu" in bot.messages[0][1]

    # Restart, double schedule or a second replica: nothing is sent twice.
    assert await monthly.run_monthly(bot, job_env, settings(), now=FIRST_OF_NOVEMBER) == 0
    assert len(bot.messages) == 1


async def test_claim_survives_a_restart(job_env: async_sessionmaker[AsyncSession]) -> None:
    household, _ = await seed_household(job_env)

    await monthly.run_monthly(FakeBot(), job_env, settings(), now=FIRST_OF_NOVEMBER)

    async with job_env() as session:
        already = await drafts_repo.claim_delivery(
            session, household_id=household.id, period=PERIOD
        )
    assert already is False


async def test_a_failed_send_releases_the_claim(
    job_env: async_sessionmaker[AsyncSession],
) -> None:
    _household, _owner = await seed_household(job_env)

    assert (
        await monthly.run_monthly(FakeBot(fail=True), job_env, settings(), now=FIRST_OF_NOVEMBER)
        == 0
    )

    working = FakeBot()
    assert await monthly.run_monthly(working, job_env, settings(), now=FIRST_OF_NOVEMBER) == 1
    assert len(working.messages) == 1


async def test_catch_up_only_runs_in_the_first_days(
    job_env: async_sessionmaker[AsyncSession],
) -> None:
    await seed_household(job_env)
    bot = FakeBot()

    assert (
        await monthly.catch_up(
            bot, job_env, settings(), now=datetime(2026, 11, 2, 20, 0, tzinfo=JAKARTA)
        )
        == 1
    )
    assert len(bot.messages) == 1

    # The claim stops a second catch-up, and a week later the window has closed anyway.
    assert (
        await monthly.catch_up(
            bot, job_env, settings(), now=datetime(2026, 11, 2, 21, 0, tzinfo=JAKARTA)
        )
        == 0
    )
    assert (
        await monthly.catch_up(
            bot, job_env, settings(), now=datetime(2026, 11, 8, 9, 0, tzinfo=JAKARTA)
        )
        == 0
    )


async def test_two_households_each_get_their_own_report(
    job_env: async_sessionmaker[AsyncSession],
) -> None:
    await seed_household(job_env, telegram_id=555000111)
    await seed_household(job_env, telegram_id=555000222)
    bot = FakeBot()

    assert await monthly.run_monthly(bot, job_env, settings(), now=FIRST_OF_NOVEMBER) == 2
    assert len(bot.messages) == 2
    assert {chat for chat, _ in bot.messages} == {555000111, 555000222}


async def test_household_without_an_owner_is_skipped(
    job_env: async_sessionmaker[AsyncSession],
) -> None:
    from hb_db.repositories import households as households_repo

    household, owner = await seed_household(job_env)
    async with job_env() as session:
        found = await session.get(type(owner), owner.id)
        await households_repo.remove_member(session, found)  # type: ignore[arg-type]
        await session.commit()

    bot = FakeBot()
    assert await monthly.run_monthly(bot, job_env, settings(), now=FIRST_OF_NOVEMBER) == 0
    assert bot.messages == []
    _ = household


def test_scheduler_registers_the_monthly_report_at_0900_on_the_first() -> None:
    from apscheduler.schedulers.asyncio import AsyncIOScheduler

    scheduler = monthly.build_scheduler(FakeBot(), None, settings())  # type: ignore[arg-type]

    assert isinstance(scheduler, AsyncIOScheduler)
    assert "Jakarta" in str(scheduler.timezone)
    job = scheduler.get_job("monthly-report")
    assert job is not None
    assert str(job.trigger) == "cron[day='1', hour='9', minute='0']"


async def test_the_report_goes_to_the_linked_group_instead_of_the_owner(
    job_env: async_sessionmaker[AsyncSession],
) -> None:
    from hb_db.repositories import households as households_repo

    household, owner = await seed_household(job_env)
    async with job_env() as session:
        stored = await session.get(type(household), household.id)
        assert stored is not None
        await households_repo.link_group(session, stored, -1009876543210)
        await session.commit()

    bot = FakeBot()
    assert await monthly.run_monthly(bot, job_env, settings(), now=FIRST_OF_NOVEMBER) == 1
    assert bot.messages and bot.messages[0][0] == -1009876543210
    assert all(chat_id != owner.telegram_id for chat_id, _ in bot.messages)


async def test_an_explicit_chat_id_still_wins_for_a_one_off_report(
    job_env: async_sessionmaker[AsyncSession],
) -> None:
    from finance_bot.jobs.monthly import send_report
    from hb_db.repositories import households as households_repo

    household, _owner = await seed_household(job_env)
    async with job_env() as session:
        stored = await session.get(type(household), household.id)
        assert stored is not None
        await households_repo.link_group(session, stored, -100111)
        result = await send_report(
            FakeBot(),
            session,
            household=stored,
            period=PERIOD,
            settings=settings(),
            chat_id=12345,
        )
        await session.commit()
    assert result.value == "sent"


# --------------------------------------------------------------------------- bill reminders


async def _make_bill(
    job_env: async_sessionmaker[AsyncSession],
    household: Any,
    *,
    name: str = "Listrik",
    amount: int = 450_000,
    day: int = 20,
) -> Any:
    from hb_db.repositories import bills as bills_repo
    from hb_db.repositories.categories import resolve

    async with job_env() as session:
        stored = await session.get(type(household), household.id)
        assert stored is not None
        category = await resolve(session, stored.id, "tagihan")
        bill = await bills_repo.create_bill(
            session,
            household_id=stored.id,
            name=name,
            amount_minor=amount,
            category_id=category.id,
            day_of_month=day,
        )
        await session.commit()
        return bill


async def _link_group(
    job_env: async_sessionmaker[AsyncSession], household: Any, chat_id: int
) -> None:
    from hb_db.repositories import households as households_repo

    async with job_env() as session:
        stored = await session.get(type(household), household.id)
        assert stored is not None
        await households_repo.link_group(session, stored, chat_id)
        await session.commit()


def test_the_scheduler_registers_the_daily_bill_job() -> None:
    from finance_bot.jobs.monthly import build_scheduler

    scheduler = build_scheduler(FakeBot(), None, settings())  # type: ignore[arg-type]
    job_ids = {job.id for job in scheduler.get_jobs()}
    assert "bill-reminders" in job_ids and "monthly-report" in job_ids
    bill_job = scheduler.get_job("bill-reminders")
    assert bill_job is not None
    assert str(bill_job.trigger) == "cron[hour='8', minute='0']"


async def test_a_bill_due_tomorrow_gets_one_reminder_in_the_group(
    job_env: async_sessionmaker[AsyncSession],
) -> None:
    from finance_bot.jobs import bills as bill_jobs

    household, _owner = await seed_household(job_env)
    await _link_group(job_env, household, -100777)
    await _make_bill(job_env, household, day=20)
    bot = FakeBot()
    the_day_before = datetime(2026, 12, 19, 8, 0, tzinfo=JAKARTA)

    assert await bill_jobs.run_bill_reminders(bot, job_env, settings(), now=the_day_before) == 1
    assert len(bot.messages) == 1
    chat_id, text = bot.messages[0]
    assert chat_id == -100777
    assert "Listrik" in text and "450.000" in text and "besok" in text and "20 Des 2026" in text

    # A restart or a second run the same day sends nothing again.
    assert await bill_jobs.run_bill_reminders(bot, job_env, settings(), now=the_day_before) == 0
    assert len(bot.messages) == 1


async def test_the_due_date_itself_has_its_own_reminder(
    job_env: async_sessionmaker[AsyncSession],
) -> None:
    from finance_bot.jobs import bills as bill_jobs

    household, _owner = await seed_household(job_env)
    await _make_bill(job_env, household, name="Internet", amount=300_000, day=20)
    bot = FakeBot()
    due_day = datetime(2026, 12, 20, 8, 0, tzinfo=JAKARTA)

    assert await bill_jobs.run_bill_reminders(bot, job_env, settings(), now=due_day) == 1
    assert len(bot.messages) == 1 and "hari ini" in bot.messages[0][1]


async def test_a_bill_that_is_not_due_sends_nothing(
    job_env: async_sessionmaker[AsyncSession],
) -> None:
    from finance_bot.jobs import bills as bill_jobs

    household, _owner = await seed_household(job_env)
    await _make_bill(job_env, household, day=20)
    bot = FakeBot()
    assert (
        await bill_jobs.run_bill_reminders(
            bot, job_env, settings(), now=datetime(2026, 12, 10, 8, 0, tzinfo=JAKARTA)
        )
        == 0
    )
    assert bot.messages == []


async def test_a_paid_bill_is_not_reminded(
    job_env: async_sessionmaker[AsyncSession],
) -> None:
    from datetime import date

    from finance_bot.jobs import bills as bill_jobs
    from finance_bot.services import bills as bill_service
    from hb_db.repositories import bills as bills_repo

    household, owner = await seed_household(job_env)
    bill = await _make_bill(job_env, household, day=20)
    async with job_env() as session:
        stored_household = await session.get(type(household), household.id)
        stored_owner = await session.get(type(owner), owner.id)
        stored_bill = await bills_repo.get_bill(session, bill.id)
        assert stored_household and stored_owner and stored_bill
        await bill_service.record_payment(
            session,
            bill=stored_bill,
            user=stored_owner,
            household=stored_household,
            due=date(2026, 12, 20),
        )
        await session.commit()

    bot = FakeBot()
    sent = await bill_jobs.run_bill_reminders(
        bot, job_env, settings(), now=datetime(2026, 12, 19, 8, 0, tzinfo=JAKARTA)
    )
    assert sent == 0 and bot.messages == []


async def test_an_unlinked_household_gets_the_reminder_privately(
    job_env: async_sessionmaker[AsyncSession],
) -> None:
    from finance_bot.jobs import bills as bill_jobs

    household, owner = await seed_household(job_env)
    await _make_bill(job_env, household, day=20)
    bot = FakeBot()
    sent = await bill_jobs.run_bill_reminders(
        bot, job_env, settings(), now=datetime(2026, 12, 19, 8, 0, tzinfo=JAKARTA)
    )
    assert sent == 1 and bot.messages[0][0] == owner.telegram_id


async def test_day_31_is_clamped_in_february(
    job_env: async_sessionmaker[AsyncSession],
) -> None:
    from finance_bot.jobs import bills as bill_jobs

    household, _owner = await seed_household(job_env)
    await _make_bill(job_env, household, name="Sewa", amount=1_000_000, day=31)
    bot = FakeBot()
    sent = await bill_jobs.run_bill_reminders(
        bot, job_env, settings(), now=datetime(2027, 2, 27, 8, 0, tzinfo=JAKARTA)
    )
    assert sent == 1 and "besok" in bot.messages[0][1] and "28 Feb 2027" in bot.messages[0][1]


async def test_a_bill_due_on_the_first_is_reminded_on_the_last_day_of_the_month_before(
    job_env: async_sessionmaker[AsyncSession],
) -> None:
    from finance_bot.jobs import bills as bill_jobs

    household, _owner = await seed_household(job_env)
    await _make_bill(job_env, household, name="Langganan", amount=99_000, day=1)
    bot = FakeBot()
    sent = await bill_jobs.run_bill_reminders(
        bot, job_env, settings(), now=datetime(2026, 12, 31, 8, 0, tzinfo=JAKARTA)
    )
    assert sent == 1 and "besok" in bot.messages[0][1] and "1 Jan 2027" in bot.messages[0][1]


# --------------------------------------------------------------------------- weekly summary


MONDAY = datetime(2026, 12, 28, 8, 0, tzinfo=JAKARTA)  # ISO week 53; last week is W52
TUESDAY = datetime(2026, 12, 29, 8, 0, tzinfo=JAKARTA)
WEDNESDAY = datetime(2026, 12, 30, 8, 0, tzinfo=JAKARTA)


async def test_the_weekly_summary_goes_out_on_monday_once(
    job_env: async_sessionmaker[AsyncSession],
) -> None:
    from finance_bot.jobs import weekly as weekly_jobs

    household, _owner = await seed_household(job_env)
    await _link_group(job_env, household, -1008888)
    bot = FakeBot()

    assert await weekly_jobs.run_weekly(bot, job_env, settings(), now=MONDAY) == 1
    assert len(bot.messages) == 1
    chat_id, text = bot.messages[0]
    assert chat_id == -1008888
    assert "Ringkasan minggu lalu" in text and "Minggu 52, 2026" in text

    assert await weekly_jobs.run_weekly(bot, job_env, settings(), now=MONDAY) == 0
    assert len(bot.messages) == 1


async def test_the_weekly_summary_catches_up_on_tuesday_and_is_silent_on_wednesday(
    job_env: async_sessionmaker[AsyncSession],
) -> None:
    from finance_bot.jobs import weekly as weekly_jobs

    _household, owner = await seed_household(job_env)
    bot = FakeBot()

    assert await weekly_jobs.run_weekly(bot, job_env, settings(), now=WEDNESDAY) == 0
    assert bot.messages == []

    assert await weekly_jobs.run_weekly(bot, job_env, settings(), now=TUESDAY) == 1
    assert bot.messages[0][0] == owner.telegram_id  # no group linked: the owner privately
    assert "Minggu 52, 2026" in bot.messages[0][1]  # still last week, not the current one


def test_the_scheduler_registers_the_weekly_summary() -> None:
    scheduler = monthly.build_scheduler(FakeBot(), None, settings())  # type: ignore[arg-type]
    job = scheduler.get_job("weekly-summary")
    assert job is not None
    assert str(job.trigger) == "cron[day_of_week='0', hour='8', minute='0']"


# --------------------------------------------------------------------------- daily nudge


EVENING = datetime(2026, 12, 29, 20, 0, tzinfo=JAKARTA)


def test_the_scheduler_registers_the_daily_nudge() -> None:
    scheduler = monthly.build_scheduler(FakeBot(), None, settings())  # type: ignore[arg-type]
    job = scheduler.get_job("daily-nudge")
    assert job is not None and str(job.trigger) == "cron[hour='20', minute='0']"


async def test_a_day_without_entries_gets_one_nudge_in_the_group(
    job_env: async_sessionmaker[AsyncSession],
) -> None:
    from finance_bot.jobs import nudge

    household, _owner = await seed_household(job_env)
    await _link_group(job_env, household, -1006666)
    bot = FakeBot()

    assert await nudge.run_nudges(bot, job_env, settings(), now=EVENING) == 1
    assert len(bot.messages) == 1
    chat_id, text = bot.messages[0]
    assert chat_id == -1006666
    assert "Belum ada catatan" in text and "catat makan siang 45rb" in text

    assert await nudge.run_nudges(bot, job_env, settings(), now=EVENING) == 0
    assert len(bot.messages) == 1


async def test_a_day_with_an_entry_gets_no_nudge(
    job_env: async_sessionmaker[AsyncSession],
) -> None:
    from finance_bot.jobs import nudge
    from hb_db.repositories import transactions as tx_repo
    from hb_db.repositories.categories import resolve

    household, owner = await seed_household(job_env)
    async with job_env() as session:
        from hb_db.models import Account

        stored_owner = await session.get(type(owner), owner.id)
        assert stored_owner is not None
        account = (
            await session.get(Account, stored_owner.default_account_id)
            if stored_owner.default_account_id
            else None
        )
        assert account is not None
        category = await resolve(session, household.id, "makan")
        entry = await tx_repo.create_transaction(
            session,
            household_id=household.id,
            created_by=owner.id,
            account_id=account.id,
            category_id=category.id,
            amount_minor=15_000,
            currency="IDR",
            occurred_at=EVENING,
            merchant="Kopi",
        )
        # created_at defaults to the real clock; pin it to the day under test so this stays
        # deterministic whenever the suite runs.
        entry.created_at = EVENING
        session.add(entry)
        await session.commit()

    bot = FakeBot()
    assert await nudge.run_nudges(bot, job_env, settings(), now=EVENING) == 0
    assert bot.messages == []


async def test_the_nudge_switch_off_silences_it_and_unlinked_goes_privately(
    job_env: async_sessionmaker[AsyncSession],
) -> None:
    from finance_bot.jobs import nudge
    from hb_db.repositories import households as households_repo

    household, owner = await seed_household(job_env)
    bot = FakeBot()

    assert await nudge.run_nudges(bot, job_env, settings(), now=EVENING) == 1
    assert bot.messages[0][0] == owner.telegram_id
    assert "<code>catat" not in bot.messages[0][1]  # no trigger word needed privately

    async with job_env() as session:
        stored = await session.get(type(household), household.id)
        assert stored is not None
        await households_repo.set_daily_nudge(session, stored, False)
        await session.commit()

    later = datetime(2026, 12, 30, 20, 0, tzinfo=JAKARTA)
    assert await nudge.run_nudges(bot, job_env, settings(), now=later) == 0
    assert len(bot.messages) == 1


# --------------------------------------------------------------------------- year in review


NEW_YEAR = datetime(2027, 1, 1, 9, 0, tzinfo=JAKARTA)


def test_the_scheduler_registers_the_yearly_review() -> None:
    scheduler = monthly.build_scheduler(FakeBot(), None, settings())  # type: ignore[arg-type]
    job = scheduler.get_job("yearly-review")
    assert job is not None
    assert str(job.trigger) == "cron[month='1', day='1', hour='9', minute='0']"


async def test_the_yearly_review_goes_out_on_new_years_day_once(
    job_env: async_sessionmaker[AsyncSession],
) -> None:
    from finance_bot.jobs import yearly as yearly_jobs

    household, _owner = await seed_household(job_env)
    await _link_group(job_env, household, -1009999)
    bot = FakeBot()

    assert await yearly_jobs.run_yearly(bot, job_env, settings(), now=NEW_YEAR) == 1
    assert len(bot.messages) == 1
    chat_id, text = bot.messages[0]
    assert chat_id == -1009999
    assert "Rekap tahunan 2026" in text

    assert await yearly_jobs.run_yearly(bot, job_env, settings(), now=NEW_YEAR) == 0
    assert len(bot.messages) == 1


async def test_the_yearly_review_catches_up_in_the_first_week_only(
    job_env: async_sessionmaker[AsyncSession],
) -> None:
    from finance_bot.jobs import yearly as yearly_jobs

    _household, owner = await seed_household(job_env)
    bot = FakeBot()

    assert (
        await yearly_jobs.run_yearly(
            bot, job_env, settings(), now=datetime(2027, 1, 8, 9, 0, tzinfo=JAKARTA)
        )
        == 0
    )
    assert (
        await yearly_jobs.run_yearly(
            bot, job_env, settings(), now=datetime(2027, 7, 1, 9, 0, tzinfo=JAKARTA)
        )
        == 0
    )
    assert bot.messages == []

    assert (
        await yearly_jobs.run_yearly(
            bot, job_env, settings(), now=datetime(2027, 1, 7, 9, 0, tzinfo=JAKARTA)
        )
        == 1
    )
    assert bot.messages[0][0] == owner.telegram_id  # unlinked: the owner privately
    assert "Rekap tahunan 2026" in bot.messages[0][1]
