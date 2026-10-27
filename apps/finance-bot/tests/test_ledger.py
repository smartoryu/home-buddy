"""Draft lifecycle: what is stored, what is rendered, what reaches the ledger."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from finance_bot.services import ledger
from hb_core import ExtractedTransaction, TransactionSource
from hb_db.models import Draft, Household, User
from hb_db.repositories import drafts as drafts_repo
from hb_db.repositories import transactions as transactions_repo

JAKARTA = ZoneInfo("Asia/Jakarta")
SHA = "c" * 64


def extracted(**overrides: object) -> ExtractedTransaction:
    data: dict[str, object] = {
        "amount": 45_000,
        "merchant": "Sate Taichan",
        "occurred_at": datetime(2026, 10, 12, 19, 30, tzinfo=JAKARTA),
        "category_slug": "makan",
        "confidence": 0.9,
        "items": [
            {"name": "Sate ayam", "qty": 2, "unit_amount": 20_000, "total_amount": 40_000},
            {"name": "Es teh", "qty": 1, "unit_amount": 5_000, "total_amount": 5_000},
        ],
    }
    data.update(overrides)
    return ExtractedTransaction.model_validate(data)


async def make_draft(
    session: AsyncSession,
    household: Household,
    user: User,
    *,
    data: ExtractedTransaction | None = None,
    sha: str | None = SHA,
    file_id: str | None = "file-1",
) -> Draft:
    return await ledger.create_draft(
        session,
        user=user,
        household=household,
        chat_id=1,
        extracted=data or extracted(),
        source=TransactionSource.PHOTO,
        telegram_file_id=file_id,
        sha256=sha,
        extracted_by="deepseek:deepseek-flash",
    )


async def test_draft_round_trips_the_payload(
    session: AsyncSession, household: Household, owner: User
) -> None:
    draft = await make_draft(session, household, owner)
    payload = ledger.payload_of(draft)

    assert payload.source is TransactionSource.PHOTO
    assert payload.sha256 == SHA
    assert payload.extracted_by == "deepseek:deepseek-flash"
    assert payload.extracted.amount == 45_000
    assert len(payload.extracted.items) == 2


async def test_save_writes_the_ledger_and_the_attachment(
    session: AsyncSession, household: Household, owner: User
) -> None:
    draft = await make_draft(session, household, owner)

    view = await ledger.save_draft(session, draft=draft, user=owner, household=household)

    assert view.amount_minor == 45_000
    assert view.category_slug == "makan"
    assert view.merchant == "Sate Taichan"
    assert view.source == "photo"
    assert draft.status == "saved"

    attachment = await transactions_repo.find_by_sha(session, SHA)
    assert attachment is not None and attachment.transaction_id == view.id

    transaction = await transactions_repo.get_transaction(session, view.id, household.id)
    assert transaction is not None and len(transaction.items) == 2


async def test_a_draft_can_only_be_saved_once(
    session: AsyncSession, household: Household, owner: User
) -> None:
    draft = await make_draft(session, household, owner)
    await ledger.save_draft(session, draft=draft, user=owner, household=household)

    with pytest.raises(ledger.DraftError, match="sudah diproses"):
        await ledger.save_draft(session, draft=draft, user=owner, household=household)


async def test_someone_elses_draft_cannot_be_saved(
    session: AsyncSession, household: Household, owner: User
) -> None:
    from hb_db.repositories.households import create_member

    draft = await make_draft(session, household, owner)
    other = await create_member(
        session, household_id=household.id, telegram_id=999, display_name="Budi"
    )

    with pytest.raises(ledger.DraftError, match="bukan milikmu"):
        await ledger.save_draft(session, draft=draft, user=other, household=household)


async def test_category_override_changes_the_saved_row(
    session: AsyncSession, household: Household, owner: User
) -> None:
    draft = await make_draft(session, household, owner)
    label = await ledger.category_change(session, draft=draft, slug="belanja")
    assert "Belanja" in label

    view = await ledger.save_draft(session, draft=draft, user=owner, household=household)
    assert view.category_slug == "belanja"


async def test_amount_and_date_overrides(
    session: AsyncSession, household: Household, owner: User
) -> None:
    draft = await make_draft(session, household, owner)
    another_day = datetime(2026, 10, 3, 9, 0, tzinfo=JAKARTA)

    view = await ledger.save_draft(
        session,
        draft=draft,
        user=owner,
        household=household,
        amount_override=54_000,
        occurred_at_override=another_day,
    )

    assert view.amount_minor == 54_000
    assert view.occurred_at.day == 3


async def test_account_index_selects_the_account(
    session: AsyncSession, household: Household, owner: User
) -> None:
    from hb_db.repositories.households import create_account

    second = await create_account(session, household_id=household.id, name="BCA", kind="bank")
    draft = await make_draft(session, household, owner)

    accounts = await ledger.account_options(session, household)
    index = [account.id for account in accounts].index(second.id)
    view = await ledger.save_draft(
        session, draft=draft, user=owner, household=household, account_index=index
    )

    assert view.account_name == "BCA"


async def test_discard_leaves_no_transaction(
    session: AsyncSession, household: Household, owner: User
) -> None:
    draft = await make_draft(session, household, owner)
    await ledger.discard_draft(session, draft=draft, user=owner)

    assert draft.status == "discarded"
    assert await transactions_repo.count_for_household(session, household.id) == 0


async def test_duplicate_detection_after_a_save(
    session: AsyncSession, household: Household, owner: User
) -> None:
    draft = await make_draft(session, household, owner)
    assert (
        await ledger.duplicate_transaction(session, household_id=household.id, sha256=SHA) is None
    )

    view = await ledger.save_draft(session, draft=draft, user=owner, household=household)
    duplicate = await ledger.duplicate_transaction(session, household_id=household.id, sha256=SHA)

    assert duplicate is not None and duplicate.id == view.id


async def test_duplicate_detection_is_household_scoped(
    session: AsyncSession, household: Household, owner: User
) -> None:
    from hb_db.repositories.households import bootstrap_household

    draft = await make_draft(session, household, owner)
    await ledger.save_draft(session, draft=draft, user=owner, household=household)

    other, _ = await bootstrap_household(
        session, telegram_id=777, display_name="Lain", household_name="Rumah Lain"
    )
    assert await ledger.duplicate_transaction(session, household_id=other.id, sha256=SHA) is None


async def test_month_total_only_counts_confirmed_rows(
    session: AsyncSession, household: Household, owner: User
) -> None:
    draft = await make_draft(session, household, owner)
    view = await ledger.save_draft(session, draft=draft, user=owner, household=household)

    transaction = await transactions_repo.get_transaction(session, view.id, household.id)
    assert transaction is not None
    await transactions_repo.void_transaction(session, transaction, editor=owner)

    assert await ledger.month_total(session, household) == 0


def test_rendering_flags_a_draft_that_needs_review(household: Household) -> None:
    payload = ledger.DraftPayload(  # type: ignore[attr-defined]
        extracted=extracted(
            confidence=0.4,
            items=[{"name": "Sate", "total_amount": 25_000}],
        ),
        source=TransactionSource.PHOTO,
    )

    text = ledger.draft_text(payload, household=household)

    assert "Perlu dicek" in text
    assert "Rp 45.000" in text
    assert "Sate Taichan" in text


def test_rendering_shows_items_and_confidence_source(household: Household) -> None:
    payload = ledger.DraftPayload(  # type: ignore[attr-defined]
        extracted=extracted(),
        source=TransactionSource.PHOTO,
        extracted_by="deepseek:deepseek-flash",
    )

    text = ledger.draft_text(payload, household=household)

    assert "2× Sate ayam" in text
    assert "dibaca oleh deepseek:deepseek-flash" in text
    assert "Perlu dicek" not in text


def test_duplicate_text_names_the_existing_transaction(household: Household) -> None:
    from uuid import uuid4

    from hb_db.repositories.views import TransactionView

    view = TransactionView(
        id=uuid4(),
        amount_minor=45_000,
        currency="IDR",
        occurred_at=datetime(2026, 10, 12, 19, 30, tzinfo=JAKARTA),
        merchant="Sate Taichan",
        note=None,
        category_slug="makan",
        category_name="Makan & Minum",
        category_icon="🍜",
        category_kind="expense",
        account_id=uuid4(),
        account_name="Tunai",
        created_by=uuid4(),
        member_name="Ayu",
        source="photo",
        status="confirmed",
    )

    text = ledger.duplicate_text(view, household=household)
    assert "sudah pernah dicatat" in text
    assert "Rp 45.000" in text


async def test_expired_drafts_do_not_block_new_ones(
    session: AsyncSession, household: Household, owner: User
) -> None:
    first = await make_draft(session, household, owner)
    await drafts_repo.close_draft(session, first, "discarded")  # type: ignore[arg-type]

    second = await make_draft(session, household, owner, sha="d" * 64)
    assert second.id != first.id


def test_sha256_is_stable() -> None:
    assert ledger.sha256_of(b"abc") == ledger.sha256_of(b"abc")
    assert ledger.sha256_of(b"abc") != ledger.sha256_of(b"abd")
