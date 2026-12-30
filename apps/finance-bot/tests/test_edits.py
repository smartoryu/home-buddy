"""Any-member edits: attribution, notification, undo, and draft field edits."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from finance_bot.services import edits, ledger
from hb_core import ExtractedTransaction, TransactionSource
from hb_db.models import Household, Transaction, User
from hb_db.repositories import transactions as transactions_repo
from hb_db.repositories.categories import resolve
from hb_db.repositories.households import create_member, default_account

JAKARTA = ZoneInfo("Asia/Jakarta")


class FakeBot:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.sent: list[tuple[int, str]] = []

    async def send_message(self, chat_id: int, text: str, **_: Any) -> None:
        self.sent.append((chat_id, text))
        if self.fail:
            raise edits.TelegramAPIError(method="sendMessage", message="blocked by user")


async def make_transaction(
    session: AsyncSession, household: Household, owner: User, amount: int = 45_000
) -> Transaction:
    account = await default_account(session, owner)
    category = await resolve(session, household.id, "makan")
    return await transactions_repo.create_transaction(
        session,
        household_id=household.id,
        created_by=owner.id,
        account_id=account.id,
        category_id=category.id,
        amount_minor=amount,
        currency="IDR",
        occurred_at=datetime(2026, 10, 12, 19, 30, tzinfo=JAKARTA),
        merchant="Sate Taichan",
        source=TransactionSource.TEXT,
    )


async def second_member(session: AsyncSession, household: Household) -> User:
    return await create_member(
        session,
        household_id=household.id,
        telegram_id=777001,
        display_name="Budi",
        username="budi",
    )


async def test_another_member_edits_and_the_author_is_told(
    session: AsyncSession, household: Household, owner: User
) -> None:
    transaction = await make_transaction(session, household, owner)
    editor = await second_member(session, household)
    bot = FakeBot()

    outcome = await edits.edit_transaction_field(
        session,
        transaction=transaction,
        editor=editor,
        household=household,
        field="amount",
        raw_value="54rb",
        bot=bot,  # type: ignore[arg-type]
    )

    assert outcome.is_foreign and outcome.notified
    assert outcome.view.amount_minor == 54_000
    assert outcome.edit.edited_by == editor.id
    assert outcome.edit.original_author_id == owner.id
    assert outcome.edit.before["amount_minor"] == 45_000
    assert outcome.edit.after["amount_minor"] == 54_000

    assert len(bot.sent) == 1
    chat_id, text = bot.sent[0]
    assert chat_id == owner.telegram_id
    assert "@budi" in text
    assert "Rp 45.000 → Rp 54.000" in text


async def test_editing_your_own_transaction_does_not_notify(
    session: AsyncSession, household: Household, owner: User
) -> None:
    transaction = await make_transaction(session, household, owner)
    bot = FakeBot()

    outcome = await edits.edit_transaction_field(
        session,
        transaction=transaction,
        editor=owner,
        household=household,
        field="merchant",
        raw_value="Sate Taichan Senayan",
        bot=bot,  # type: ignore[arg-type]
    )

    assert not outcome.is_foreign
    assert not outcome.notified
    assert bot.sent == []


async def test_a_blocked_bot_does_not_block_the_correction(
    session: AsyncSession, household: Household, owner: User
) -> None:
    transaction = await make_transaction(session, household, owner)
    editor = await second_member(session, household)
    bot = FakeBot(fail=True)

    outcome = await edits.edit_transaction_field(
        session,
        transaction=transaction,
        editor=editor,
        household=household,
        field="amount",
        raw_value="46rb",
        bot=bot,  # type: ignore[arg-type]
    )

    assert outcome.view.amount_minor == 46_000
    assert not outcome.notified


async def test_unchanged_value_is_an_error_not_a_silent_noop(
    session: AsyncSession, household: Household, owner: User
) -> None:
    transaction = await make_transaction(session, household, owner)
    with pytest.raises(edits.EditError, match="sudah sama"):
        await edits.edit_transaction_field(
            session,
            transaction=transaction,
            editor=owner,
            household=household,
            field="amount",
            raw_value="45.000",
        )


async def test_category_edit_resolves_the_slug(
    session: AsyncSession, household: Household, owner: User
) -> None:
    transaction = await make_transaction(session, household, owner)
    outcome = await edits.edit_transaction_field(
        session,
        transaction=transaction,
        editor=owner,
        household=household,
        field="category",
        raw_value="transport",
    )
    assert outcome.view.category_slug == "transport"


@pytest.mark.parametrize(
    ("field", "raw", "expected"),
    [
        ("amount", "54rb", 54_000),
        ("merchant", "  Warung   Bu Tini ", "Warung Bu Tini"),
    ],
)
def test_parse_field_value(field: str, raw: str, expected: object) -> None:
    assert edits.parse_field_value(field, raw) == expected


def test_parse_field_value_rejects_nonsense() -> None:
    with pytest.raises(edits.EditError, match="Nominalnya"):
        edits.parse_field_value("amount", "banyak")
    with pytest.raises(edits.EditError, match="Tanggalnya"):
        edits.parse_field_value("date", "kemarin lusa")
    with pytest.raises(edits.EditError, match="kosong"):
        edits.parse_field_value("merchant", "   ")
    with pytest.raises(edits.EditError, match="Catatannya kosong"):
        edits.parse_field_value("note", "  ")
    with pytest.raises(edits.EditError, match="tidak dikenal"):
        edits.parse_field_value("warna", "x")
    assert edits.parse_field_value("note", "  untuk   arisan ") == "untuk arisan"


async def test_undo_voids_only_your_own_last_transaction(
    session: AsyncSession, household: Household, owner: User
) -> None:
    editor = await second_member(session, household)
    await make_transaction(session, household, owner, amount=10_000)
    discarded = await edits.undo_last(session, user=editor, household=household)

    assert discarded is None  # nothing of Budi's to undo
    assert await transactions_repo.count_for_household(session, household.id) == 1

    mine = await edits.undo_last(session, user=owner, household=household)
    assert mine is not None and mine.id == mine.id
    transaction = await transactions_repo.get_transaction(session, mine.id, household.id)
    assert transaction is not None and str(transaction.status) == "void"

    trail = await transactions_repo.history(session, transaction.id)
    assert trail and trail[0].after["status"] == "void"


async def test_edit_history_lists_recent_corrections(
    session: AsyncSession, household: Household, owner: User
) -> None:
    transaction = await make_transaction(session, household, owner)
    editor = await second_member(session, household)
    await edits.edit_transaction_field(
        session,
        transaction=transaction,
        editor=editor,
        household=household,
        field="amount",
        raw_value="50rb",
    )

    rows = await edits.recent_edits(session, household.id)
    assert len(rows) == 1
    view, _edit, who = rows[0]
    assert view.id == transaction.id
    assert who is not None and who.id == editor.id


async def test_draft_field_edits_update_the_payload(
    session: AsyncSession, household: Household, owner: User
) -> None:
    draft = await ledger.create_draft(
        session,
        user=owner,
        household=household,
        chat_id=1,
        extracted=ExtractedTransaction.model_validate(
            {
                "amount": 45_000,
                "confidence": 0.4,
                "items": [{"name": "Sate", "total_amount": 25_000}],
            }
        ),
        source=TransactionSource.PHOTO,
    )

    label = await edits.apply_draft_field(
        session, draft=draft, household=household, field="amount", raw_value="54rb"
    )
    assert label == "Rp 54.000"

    payload = ledger.payload_of(draft)
    assert payload.extracted.amount == 54_000
    assert payload.extracted.confidence >= 0.95
    assert payload.extracted.items == []  # a human confirmed the total
    assert not payload.extracted.needs_review

    await edits.apply_draft_field(
        session, draft=draft, household=household, field="date", raw_value="12/10"
    )
    await edits.apply_draft_field(
        session, draft=draft, household=household, field="merchant", raw_value="Sate Senayan"
    )
    await edits.apply_draft_field(
        session, draft=draft, household=household, field="category", raw_value="belanja"
    )

    payload = ledger.payload_of(draft)
    assert payload.extracted.occurred_at is not None
    assert payload.extracted.merchant == "Sate Senayan"
    assert payload.extracted.category_slug == "belanja"


async def test_draft_field_edit_rejects_a_bad_field(
    session: AsyncSession, household: Household, owner: User
) -> None:
    draft = await ledger.create_draft(
        session,
        user=owner,
        household=household,
        chat_id=1,
        extracted=ExtractedTransaction(amount=1_000, confidence=0.9),
        source=TransactionSource.TEXT,
    )
    with pytest.raises(edits.EditError, match="tidak bisa diubah"):
        await edits.apply_draft_field(
            session, draft=draft, household=household, field="kind", raw_value="income"
        )


def test_change_summary_per_field() -> None:
    from finance_bot.services.edits import change_summary
    from hb_db.repositories.views import TransactionView

    base = dict(
        id=UUID(int=1),
        currency="IDR",
        occurred_at=datetime(2026, 10, 12, 12, tzinfo=JAKARTA),
        note=None,
        category_slug="makan",
        category_name="Makan & Minum",
        category_icon="🍜",
        category_kind="expense",
        account_id=UUID(int=2),
        account_name="Tunai",
        created_by=UUID(int=3),
        member_name="Ayu",
        source="text",
        status="confirmed",
    )
    before = TransactionView(amount_minor=45_000, merchant="Sate", **base)  # type: ignore[arg-type]
    after = TransactionView(amount_minor=54_000, merchant="Sate Baru", **base)  # type: ignore[arg-type]

    assert change_summary(before, after, "amount") == "Rp 45.000 → Rp 54.000"
    assert change_summary(before, after, "merchant") == "Sate → Sate Baru"
    assert "→" in change_summary(before, after, "date")


async def test_note_can_be_set_changed_and_cleared_with_a_trail(
    session: AsyncSession, household: Household, owner: User
) -> None:
    transaction = await make_transaction(session, household, owner)
    kw: dict[str, Any] = {"transaction": transaction, "editor": owner, "household": household}

    first = await edits.edit_transaction_field(
        session, field="note", raw_value="  untuk   arisan ", **kw
    )
    assert transaction.note == "untuk arisan"
    assert first.edit.before["note"] is None and first.edit.after["note"] == "untuk arisan"
    assert edits.change_summary(first.before, first.view, "note") == "— → untuk arisan"

    await edits.edit_transaction_field(session, field="note", raw_value="kosong", **kw)
    assert transaction.note is None

    with pytest.raises(edits.EditError, match="sudah sama"):
        await edits.edit_transaction_field(
            session, field="note", raw_value="-", **kw
        )  # already empty


async def test_a_clear_word_also_empties_the_merchant(
    session: AsyncSession, household: Household, owner: User
) -> None:
    transaction = await make_transaction(session, household, owner)
    await edits.edit_transaction_field(
        session,
        transaction=transaction,
        editor=owner,
        household=household,
        field="merchant",
        raw_value="-",
    )
    assert transaction.merchant is None


async def test_account_matches_by_name_prefix_and_rejects_the_unclear(
    session: AsyncSession, household: Household, owner: User
) -> None:
    from hb_db.repositories.households import create_account

    bca = await create_account(session, household_id=household.id, name="BCA Utama", kind="bank")
    await create_account(session, household_id=household.id, name="BCA Tabungan", kind="bank")
    gopay = await create_account(session, household_id=household.id, name="GoPay", kind="ewallet")
    usd = await create_account(
        session, household_id=household.id, name="Dollar", kind="bank", currency="USD"
    )
    transaction = await make_transaction(session, household, owner)
    kw: dict[str, Any] = {"transaction": transaction, "editor": owner, "household": household}

    outcome = await edits.edit_transaction_field(session, field="account", raw_value="go", **kw)
    assert transaction.account_id == gopay.id
    assert edits.change_summary(outcome.before, outcome.view, "account").endswith("→ GoPay")
    assert outcome.edit.after["account"] == "GoPay"

    outcome = await edits.edit_transaction_field(
        session, field="account", raw_value="bca utama", **kw
    )
    assert transaction.account_id == bca.id

    with pytest.raises(edits.EditError, match="kurang jelas"):
        await edits.edit_transaction_field(session, field="account", raw_value="bca", **kw)
    with pytest.raises(edits.EditError, match="tidak ditemukan"):
        await edits.edit_transaction_field(session, field="account", raw_value="mandiri", **kw)
    with pytest.raises(edits.EditError, match="memakai USD"):
        await edits.edit_transaction_field(session, field="account", raw_value=usd.name, **kw)
    assert transaction.account_id == bca.id  # none of the refusals changed anything


async def test_another_members_note_edit_notifies_the_author(
    session: AsyncSession, household: Household, owner: User
) -> None:
    transaction = await make_transaction(session, household, owner)
    editor = await second_member(session, household)
    bot = FakeBot()
    await edits.edit_transaction_field(
        session,
        transaction=transaction,
        editor=editor,
        household=household,
        field="note",
        raw_value="titipan <ibu>",
        bot=bot,  # type: ignore[arg-type]
    )
    text = bot.sent[0][1]
    assert "catatan" in text and "titipan &lt;ibu&gt;" in text  # escaped for HTML mode
