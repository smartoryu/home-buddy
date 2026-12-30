"""Monthly report: the numbers, the text, the chart URL and the CSV.

Everything here is deterministic and SQL-backed. The only network call is fetching a rendered
chart from QuickChart, and that is allowed to fail without taking the report with it — a chart is
nice, the totals are the point.
"""

from __future__ import annotations

import csv
import io
import json
import logging
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import quote

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from finance_bot.keyboards.reports import category_keyboard
from hb_core import MonthPeriod, format_amount
from hb_db.models import Household
from hb_db.repositories import transactions as transactions_repo
from hb_db.repositories.views import (
    CSV_COLUMNS,
    BudgetStatus,
    CategoryTotal,
    ExportRow,
    MemberTotal,
    MerchantTotal,
    MonthSummary,
)

logger = logging.getLogger(__name__)


class BotLike(Protocol):
    """The three Telegram calls a report needs; a fake implements just these.

    Signatures stay ``*args/**kwargs`` on purpose: aiogram's ``Bot`` accepts ``int | str`` chat
    ids and a dozen optional arguments, and a narrower protocol would not accept the real thing.
    """

    async def send_message(self, *args: Any, **kwargs: Any) -> Any: ...

    async def send_photo(self, *args: Any, **kwargs: Any) -> Any: ...

    async def send_document(self, *args: Any, **kwargs: Any) -> Any: ...


#: Chart palette — distinct on a phone screen, readable in both themes.
PALETTE = (
    "#e4572e",
    "#17bebb",
    "#ffc914",
    "#2e282a",
    "#76b041",
    "#5b8def",
    "#b565a7",
    "#8d6a4f",
    "#9aa0a6",
)


@dataclass(slots=True)
class Report:
    period: MonthPeriod
    summary: MonthSummary
    previous: MonthSummary
    categories: list[CategoryTotal]
    members: list[MemberTotal]
    merchants: list[MerchantTotal]
    budgets: list[BudgetStatus] = field(default_factory=list)

    @property
    def delta_minor(self) -> int:
        return int(self.summary.expense_minor) - int(self.previous.expense_minor)

    @property
    def delta_share(self) -> float | None:
        previous = int(self.previous.expense_minor)
        if previous == 0:
            return None
        return self.delta_minor / previous

    @property
    def empty(self) -> bool:
        return int(self.summary.count) == 0


async def build_report(session: AsyncSession, household: Household, period: MonthPeriod) -> Report:
    tz_name = household.timezone
    summary = await transactions_repo.summary(session, household.id, period, tz_name=tz_name)
    previous = await transactions_repo.summary(
        session, household.id, period.previous(), tz_name=tz_name
    )
    categories = await transactions_repo.category_totals(
        session, household.id, period, tz_name=tz_name
    )
    members = await transactions_repo.member_totals(session, household.id, period, tz_name=tz_name)
    merchants = await transactions_repo.merchant_totals(
        session, household.id, period, limit=5, tz_name=tz_name
    )
    budgets = await transactions_repo.budget_status(session, household.id, period, tz_name=tz_name)
    return Report(
        period=period,
        summary=summary,
        previous=previous,
        categories=categories,
        members=members,
        merchants=merchants,
        budgets=budgets,
    )


def delta_text(report: Report, currency: str) -> str:
    if report.previous.expense_minor == 0:
        return "belum ada pembanding bulan lalu"
    share = report.delta_share or 0.0
    amount = format_amount(abs(report.delta_minor), currency)
    if report.delta_minor > 0:
        return f"▲ {share:.0%} ({amount}) lebih besar dari bulan lalu"
    if report.delta_minor < 0:
        return f"▼ {abs(share):.0%} ({amount}) lebih kecil dari bulan lalu"
    return "sama dengan bulan lalu"


def render(report: Report, household: Household) -> str:
    currency = household.currency
    total = format_amount(report.summary.expense_minor, currency)
    lines = [f"<b>📊 Laporan {report.period.label}</b>", f"<i>{household.name}</i>", ""]

    if report.empty:
        lines += [
            "Belum ada transaksi bulan ini.",
            "",
            "Kirim foto struk atau tulis <i>makan siang 45rb</i> untuk mulai mencatat.",
        ]
        return "\n".join(lines)

    lines.append(f"💸 Pengeluaran: <b>{total}</b>")
    lines.append(f"   {delta_text(report, currency)}")
    if report.summary.income_minor:
        lines.append(f"💰 Pemasukan: {format_amount(report.summary.income_minor, currency)}")
        lines.append(f"🧮 Selisih: {format_amount(report.summary.net_minor, currency)}")
    lines.append(f"🧾 {report.summary.count} transaksi")

    if report.categories:
        lines += ["", "<b>Per kategori</b>"]
        for category in report.categories:
            share = (
                category.total_minor / report.summary.expense_minor
                if report.summary.expense_minor
                else 0
            )
            lines.append(
                f"{category.label} · {format_amount(category.total_minor, currency)} ({share:.0%})"
            )

    if len(report.members) > 1:
        lines += ["", "<b>Per anggota</b>"]
        for member in report.members:
            lines.append(
                f"👤 {member.name} · {format_amount(member.total_minor, currency)}"
                f" ({member.count}×)"
            )

    if report.merchants:
        lines += ["", "<b>Paling sering</b>"]
        for merchant in report.merchants:
            lines.append(
                f"🏪 {merchant.merchant} · {format_amount(merchant.total_minor, currency)}"
                f" ({merchant.count}×)"
            )

    if report.budgets:
        lines += ["", "<b>Anggaran</b>"]
        for budget in report.budgets:
            spent = format_amount(budget.spent_minor, currency)
            limit = format_amount(budget.limit_minor, currency)
            if budget.over_budget:
                lines.append(
                    f"🔴 {budget.icon} {budget.name}: <b>{spent} / {limit}</b> "
                    f"(lebih {format_amount(abs(budget.remaining_minor), currency)})"
                )
            else:
                lines.append(
                    f"🟢 {budget.icon} {budget.name}: {spent} / {limit}"
                    f" (sisa {format_amount(budget.remaining_minor, currency)})"
                )

    return "\n".join(lines)


def chart_config(report: Report, household: Household) -> dict[str, object]:
    labels = [category.name for category in report.categories]
    data = [category.total_minor for category in report.categories]
    colors = [PALETTE[index % len(PALETTE)] for index in range(len(labels))]
    return {
        "type": "doughnut",
        "data": {
            "labels": labels,
            "datasets": [
                {
                    "data": data,
                    "backgroundColor": colors,
                    "borderWidth": 0,
                }
            ],
        },
        "options": {
            "plugins": {
                "legend": {"position": "bottom", "labels": {"boxWidth": 12, "fontSize": 11}},
                "title": {
                    "display": True,
                    "text": f"Pengeluaran {report.period.label}",
                    "fontSize": 15,
                },
            },
            "cutoutPercentage": 55,
        },
    }


def chart_url(report: Report, household: Household, base_url: str) -> str | None:
    if report.empty or not report.categories:
        return None
    config = json.dumps(chart_config(report, household), separators=(",", ":"))
    if len(config) > 12_000:  # QuickChart's practical GET limit
        logger.warning("chart config too large (%s bytes), skipping image", len(config))
        return None
    return f"{base_url}?c={quote(config, safe='')}&w=620&h=420&bkg=white&f=png"


async def fetch_chart(
    url: str | None,
    *,
    client: httpx.AsyncClient | None = None,
    timeout_seconds: float = 20.0,
) -> bytes | None:
    """Fetch the rendered PNG; any failure returns ``None`` so the text still goes out."""
    if not url:
        return None
    owns_client = client is None
    http = client or httpx.AsyncClient(timeout=timeout_seconds, follow_redirects=True)
    try:
        response = await http.get(url)
        response.raise_for_status()
        content = response.content
        if not content or not content.startswith(b"\x89PNG"):
            logger.warning("chart response was not a PNG (%s bytes)", len(content))
            return None
        return content
    except httpx.HTTPError:
        logger.warning("could not fetch the chart", exc_info=True)
        return None
    finally:
        if owns_client:
            await http.aclose()


def csv_bytes(rows: list[ExportRow]) -> bytes:
    """CSV with a UTF-8 BOM: Excel on Windows otherwise mangles Indonesian text."""
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=list(CSV_COLUMNS), lineterminator="\r\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({column: getattr(row, column) for column in CSV_COLUMNS})
    return buffer.getvalue().encode("utf-8-sig")


def csv_filename(household: Household, period: MonthPeriod) -> str:
    slug = "".join(ch if ch.isalnum() else "-" for ch in household.name.lower()).strip("-")
    return f"home-buddy-{slug or 'rumah'}-{period.key}.csv"


async def deliver(
    bot: BotLike,
    chat_id: int,
    *,
    household: Household,
    period: MonthPeriod,
    session: AsyncSession,
    settings: object,
    include_csv: bool = False,
    header: str | None = None,
) -> None:
    """Send text, then chart, then (optionally) CSV.

    Text first, always: a chart or an attachment failing must never hide the numbers.
    """
    from aiogram.types import BufferedInputFile

    data = await build_report(session, household, period)
    text = render(data, household)
    if header:
        text = f"<b>{header}</b>\n\n{text}"
    # One button per category with spend: tapping opens that category's own report.
    markup = category_keyboard(data.categories, period) if data.categories else None
    await bot.send_message(chat_id, text, reply_markup=markup)

    base_url = str(getattr(settings, "quickchart_url", "https://quickchart.io/chart"))
    image = await fetch_chart(chart_url(data, household, base_url))
    if image is not None:
        await bot.send_photo(
            chat_id,
            BufferedInputFile(image, filename=f"laporan-{period.key}.png"),
            caption=f"Pengeluaran {period.label}",
        )

    if include_csv:
        payload, filename, count = await export_bytes(session, household, period)
        if count:
            await bot.send_document(
                chat_id,
                BufferedInputFile(payload, filename=filename),
                caption=f"📄 {count} transaksi · {period.label}",
            )


async def export_bytes(
    session: AsyncSession, household: Household, period: MonthPeriod
) -> tuple[bytes, str, int]:
    rows = await transactions_repo.export_rows(
        session, household.id, period, tz_name=household.timezone
    )
    return csv_bytes(rows), csv_filename(household, period), len(rows)
