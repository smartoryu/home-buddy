"""Correcting a saved entry by replying to the bot's message."""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession

from finance_bot.handlers import corrections as handler
from finance_bot.services import ledger
from finance_bot.services.corrections import Correction, parse_correction
from hb_core import (
    DraftPayload,
    DraftStatus,
    ExtractedTransaction,
    TransactionSource,
    TransactionStatus,
    utcnow,
)
from hb_db.models import Household, User
from hb_db.repositories import drafts as drafts_repo
from hb_db.repositories import transactions as transactions_repo
from hb_db.repositories.categories import resolve

JAKARTA = ZoneInfo("Asia/Jakarta")
NOW = datetime(2026, 12, 29, 10, 0, tzinfo=JAKARTA)
GROUP_CHAT = -1001234567


# --------------------------------------------------------------------------- the parser


def test_an_amount_and_its_common_prefixes() -> None:
    assert parse_correction("54rb") == Correction("amount", "54rb")
    assert parse_correction("salah, 54rb") == Correction("amount", "salah, 54rb")
    assert parse_correction("harusnya Rp 54.000") is not None
    assert parse_correction("salah, 54rb").field == "amount"  # type: ignore[union-attr]


def test_a_category_by_prefix_a_slug_or_a_name() -> None:
    assert parse_correction("kategori transport") == Correction("category", "transport")
    assert parse_correction("transport") == Correction("category", "transport")
    assert parse_correction("KATEGORI: Makan & Minum") == Correction("category", "makan")
    assert parse_correction("kategori ngawur") is None


def test_dates_kemarin_tgl_and_slashes() -> None:
    assert parse_correction("kemarin", now=NOW) == Correction("date", "28/12/2026")
    assert parse_correction("hari ini", now=NOW) == Correction("date", "29/12/2026")
    assert parse_correction("tgl 25", now=NOW) == Correction("date", "25/12/2026")
    # said on the 5th, "tgl 25" means last month's 25th
    assert parse_correction("tanggal 25", now=datetime(2026, 12, 5, 9, tzinfo=JAKARTA)) == (
        Correction("date", "25/11/2026")
    )
    assert parse_correction("25/12", now=NOW) == Correction("date", "25/12")
    assert parse_correction("2026-12-01", now=NOW) == Correction("date", "2026-12-01")


def test_a_merchant_with_di_or_toko() -> None:
    assert parse_correction("di indomaret") == Correction("merchant", "indomaret")
    assert parse_correction("toko warung bu sari") == Correction("merchant", "warung bu sari")


def test_void_words() -> None:
    for word in ("hapus", "Batal", "hapus saja", "batalkan"):
        assert parse_correction(word) == Correction("void"), word


def test_anything_else_is_not_a_correction() -> None:
    for text in ("", "   ", "halo apa kabar", "sudah?", "tolong dong"):
        assert parse_correction(text) is None, text


# --------------------------------------------------------------------------- handler plumbing


class FakeReply:
    def __init__(self, message_id: int, *, is_bot: bool = True) -> None:
        self.message_id = message_id
        self.from_user = SimpleNamespace(id=99, is_bot=is_bot)


class FakeMessage:
    def __init__(
        self,
        text: str,
        *,
        reply: FakeReply | None = None,
        chat_type: str = "group",
        chat_id: int = GROUP_CHAT,
        message_id: int = 900,
    ) -> None:
        self.text = text
        self.chat = SimpleNamespace(id=chat_id, type=chat_type)
        self.message_id = message_id
        self.from_user = SimpleNamespace(id=1, is_bot=False, first_name="Ayu", username="ayu")
        self.reply_to_message = reply
        self.answers: list[dict[str, Any]] = []

    async def answer(self, text: str, **kwargs: Any) -> None:
        self.answers.append({"text": text, **kwargs})


class FakeState:
    def __init__(self) -> None:
        self.value: str | None = None
        self.data: dict[str, Any] = {}

    async def set_state(self, value: Any) -> None:
        self.value = value

    async def get_state(self) -> str | None:
        return self.value

    async def update_data(self, **kwargs: Any) -> None:
        self.data.update(kwargs)

    async def get_data(self) -> dict[str, Any]:
        return dict(self.data)

    async def clear(self) -> None:
        self.value = None
        self.data = {}


class FakeBot:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def send_message(self, chat_id: int, text: str, **kwargs: Any) -> None:
        self.sent.append({"chat_id": chat_id, "text": text})


async def _saved(
    session: AsyncSession,
    household: Household,
    owner: User,
    *,
    amount: int = 45_000,
    merchant: str | None = "Sate",
    message_id: int = 501,
    chat_id: int = GROUP_CHAT,
    category_slug: str = "makan",
):
    extracted = ExtractedTransaction(
        amount=amount,
        currency="IDR",
        occurred_at=datetime(2026, 12, 20, 12, 0, tzinfo=JAKARTA),
        merchant=merchant,
        category_slug=category_slug,
        note="makan siang",
        confidence=0.9,
    )
    payload = DraftPayload(extracted=extracted, source=TransactionSource.TEXT)
    draft = await drafts_repo.create_draft(
        session,
        household_id=household.id,
        user_id=owner.id,
        chat_id=chat_id,
        payload=payload.model_dump(mode="json"),
        confidence=0.9,
    )
    await drafts_repo.set_draft_message(session, draft, message_id)
    await ledger.save_draft(session, draft=draft, user=owner, household=household)
    assert draft.status == DraftStatus.SAVED and draft.transaction_id is not None
    tx = await transactions_repo.get_transaction(session, draft.transaction_id, household.id)
    assert tx is not None
    return draft, tx


async def _reply(
    session: AsyncSession,
    household: Household,
    owner: User,
    text: str,
    *,
    to_message_id: int = 501,
    state: FakeState | None = None,
    bot: FakeBot | None = None,
    chat_id: int = GROUP_CHAT,
) -> FakeMessage:
    message = FakeMessage(text, reply=FakeReply(to_message_id), chat_id=chat_id)
    await handler.correct_by_reply(
        message,  # type: ignore[arg-type]
        state or FakeState(),  # type: ignore[arg-type]
        session,
        owner,
        household,
        bot or FakeBot(),
    )
    return message


# --------------------------------------------------------------------------- corrections


async def test_the_reply_filter_matches_only_saved_bot_messages(
    session: AsyncSession, household: Household, owner: User
) -> None:
    await _saved(session, household, owner, message_id=501)
    flt = handler.ReplyToSavedDraft()

    assert await flt(FakeMessage("50rb", reply=FakeReply(501)), session=session) is True
    assert await flt(FakeMessage("50rb", reply=FakeReply(999)), session=session) is False
    assert await flt(FakeMessage("50rb"), session=session) is False
    human = FakeReply(501, is_bot=False)
    assert await flt(FakeMessage("50rb", reply=human), session=session) is False


async def test_reply_with_an_amount_updates_the_transaction(
    session: AsyncSession, household: Household, owner: User
) -> None:
    _draft, tx = await _saved(session, household, owner)
    message = await _reply(session, household, owner, "salah, 50rb")

    assert tx.amount_minor == 50_000
    assert len(message.answers) == 1
    answer = message.answers[0]
    assert "nominal" in answer["text"] and "45.000" in answer["text"] and "50.000" in answer["text"]
    assert answer["reply_to_message_id"] == 900  # threaded in a group
    history = await transactions_repo.history(session, tx.id)
    assert len(history) == 1 and history[0].edited_by == owner.id


async def test_reply_with_a_category_changes_it(
    session: AsyncSession, household: Household, owner: User
) -> None:
    _draft, tx = await _saved(session, household, owner)
    await _reply(session, household, owner, "kategori transport")

    transport = await resolve(session, household.id, "transport")
    assert tx.category_id == transport.id


async def test_reply_with_kemarin_changes_the_date(
    session: AsyncSession, household: Household, owner: User
) -> None:
    _draft, tx = await _saved(session, household, owner)
    yesterday = utcnow().astimezone(JAKARTA).date() - timedelta(days=1)
    await _reply(session, household, owner, "kemarin")

    assert tx.occurred_at.astimezone(JAKARTA).date() == yesterday


async def test_reply_with_di_changes_the_merchant(
    session: AsyncSession, household: Household, owner: User
) -> None:
    _draft, tx = await _saved(session, household, owner)
    await _reply(session, household, owner, "di indomaret")
    assert tx.merchant == "indomaret"


async def test_reply_hapus_voids_the_transaction(
    session: AsyncSession, household: Household, owner: User
) -> None:
    _draft, tx = await _saved(session, household, owner)
    message = await _reply(session, household, owner, "hapus")

    assert tx.status == TransactionStatus.VOID
    assert "Dihapus" in message.answers[0]["text"]
    again = await _reply(session, household, owner, "hapus")
    assert "sudah dihapus" in again.answers[0]["text"]


async def test_an_unreadable_reply_gets_the_hint_and_changes_nothing(
    session: AsyncSession, household: Household, owner: User
) -> None:
    _draft, tx = await _saved(session, household, owner)
    message = await _reply(session, household, owner, "apa ya")

    assert message.answers == [
        {
            "text": handler.CORRECTION_HINT,
            "reply_to_message_id": 900,
            "allow_sending_without_reply": True,
        }
    ]
    assert tx.amount_minor == 45_000
    assert await transactions_repo.history(session, tx.id) == []


async def test_a_correction_of_someone_elses_entry_notifies_the_author(
    session: AsyncSession, household: Household, owner: User
) -> None:
    from hb_db.repositories.households import create_member

    _draft, tx = await _saved(session, household, owner)  # owner's entry
    member = await create_member(
        session, household_id=household.id, telegram_id=777, display_name="Budi", username="budi"
    )
    bot = FakeBot()
    message = await _reply(session, household, member, "50rb", bot=bot)

    assert tx.amount_minor == 50_000
    assert "Pemilik catatan sudah diberi tahu" in message.answers[0]["text"]
    assert bot.sent and bot.sent[0]["chat_id"] == owner.telegram_id


async def test_a_saved_batch_asks_which_line_then_applies_to_it(
    session: AsyncSession, household: Household, owner: User
) -> None:
    first, _tx1 = await _saved(session, household, owner, amount=16_000, message_id=601)
    second, tx2 = await _saved(
        session, household, owner, amount=200_000, merchant="Bensin", message_id=601
    )
    del first, second
    state = FakeState()
    message = await _reply(session, household, owner, "50rb", to_message_id=601, state=state)

    assert "beberapa catatan" in message.answers[0]["text"]
    assert "1. " in message.answers[0]["text"] and "2. " in message.answers[0]["text"]
    assert state.value is not None and len(state.data["correction_ids"]) == 2
    assert tx2.amount_minor == 200_000  # not applied yet

    pick = FakeMessage("2 150rb")
    await handler.pick_line(pick, state, session, owner, household, None)  # type: ignore[arg-type]
    assert tx2.amount_minor == 150_000
    assert state.value is None
    assert "150.000" in pick.answers[0]["text"]


async def test_pick_line_without_a_number_asks_again_and_clears_when_done(
    session: AsyncSession, household: Household, owner: User
) -> None:
    await _saved(session, household, owner, message_id=602)
    await _saved(session, household, owner, amount=20_000, message_id=602)
    state = FakeState()
    await _reply(session, household, owner, "50rb", to_message_id=602, state=state)

    bad = FakeMessage("dua 50rb")
    await handler.pick_line(bad, state, session, owner, household, None)  # type: ignore[arg-type]
    assert "contoh" in bad.answers[0]["text"]
    assert state.value is not None  # still waiting

    out_of_range = FakeMessage("9 50rb")
    await handler.pick_line(out_of_range, state, session, owner, household, None)  # type: ignore[arg-type]
    assert "1–2" in out_of_range.answers[0]["text"]


def test_a_note_and_an_account_are_read_from_their_prefixes() -> None:
    assert parse_correction("catatan: untuk arisan") == Correction("note", "untuk arisan")
    assert parse_correction("Catatan  titipan   ibu") == Correction("note", "titipan ibu")
    assert parse_correction("catatan -") == Correction("note", "-")
    assert parse_correction("note: dibayar cash") == Correction("note", "dibayar cash")
    assert parse_correction("akun bca") == Correction("account", "bca")
    assert parse_correction("Pakai akun Gopay") == Correction("account", "Gopay")
    assert parse_correction("dompet tunai") == Correction("account", "tunai")
    assert parse_correction("catatan") is None  # nothing after the word
    assert parse_correction("akun") is None


async def test_reply_with_a_note_sets_it_and_a_dash_clears_it(
    session: AsyncSession, household: Household, owner: User
) -> None:
    _draft, tx = await _saved(session, household, owner)
    message = await _reply(session, household, owner, "catatan: untuk arisan")
    assert tx.note == "untuk arisan"
    assert "catatan" in message.answers[0]["text"] and "untuk arisan" in message.answers[0]["text"]

    await _reply(session, household, owner, "catatan -")
    assert tx.note is None
    assert [e.after["note"] for e in await transactions_repo.history(session, tx.id)] == [
        "untuk arisan",
        None,
    ]


async def test_reply_with_an_account_moves_the_entry(
    session: AsyncSession, household: Household, owner: User
) -> None:
    from hb_db.repositories.households import create_account

    bca = await create_account(session, household_id=household.id, name="BCA", kind="bank")
    _draft, tx = await _saved(session, household, owner)
    message = await _reply(session, household, owner, "akun bca")

    assert tx.account_id == bca.id
    assert "akun" in message.answers[0]["text"] and "BCA" in message.answers[0]["text"]
    edit = (await transactions_repo.history(session, tx.id))[0]
    assert edit.after["account"] == "BCA" and edit.before["account"] != "BCA"


async def test_reply_with_an_unknown_account_lists_the_real_ones(
    session: AsyncSession, household: Household, owner: User
) -> None:
    _draft, tx = await _saved(session, household, owner)
    before = tx.account_id
    message = await _reply(session, household, owner, "akun ngawur")

    assert tx.account_id == before
    text = message.answers[0]["text"]
    assert "tidak ditemukan" in text and "Akun yang ada" in text
