"""Household commands: create, invite, join, list, leave."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from finance_bot.config import Settings
from finance_bot.keyboards import commands_help, confirm_leave, main_menu
from finance_bot.middlewares import AttemptLimiter
from finance_bot.replies import reply_kwargs
from finance_bot.services.household import (
    HouseholdError,
    create_household_for,
    display_name_of,
    join_household,
    leave_household,
    members_overview,
)
from hb_core import human_date, to_local
from hb_db.models import Household, User
from hb_db.repositories import households as households_repo

router = Router(name="household")


class Setup(StatesGroup):
    waiting_name = State()


def _is_group(message: Message) -> bool:
    return getattr(message.chat, "type", "private") in {"group", "supergroup"}


async def _private_chat_button(bot_instance: object | None) -> InlineKeyboardMarkup | None:
    """A one-tap button that opens a private chat with the bot (only known from its username)."""
    me = getattr(bot_instance, "me", None)
    if me is None:
        return None
    try:
        username = getattr(await me(), "username", None)
    except Exception:  # pragma: no cover - Telegram unreachable; the text still says what to do
        return None
    if not username:
        return None
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="💬 Chat pribadi dengan bot", url=f"https://t.me/{username}"
                )
            ]
        ]
    )


PRIVATE_ONLY_TEXT = (
    "Ini hanya bisa dilakukan di <b>chat pribadi</b> dengan bot, bukan di grup 🙂\n\n"
    "Buka chat pribadi dulu, lalu kirim perintahnya di sana."
)


async def _answer_private_only(
    message: Message, bot_instance: object | None, text: str = PRIVATE_ONLY_TEXT
) -> None:
    await message.answer(text, reply_markup=await _private_chat_button(bot_instance))


@router.message(CommandStart())
async def start(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    user: User | None,
    household: Household | None,
    bot_instance: object | None = None,
) -> None:
    if _is_group(message):
        # Household setup is a private thing: in a group /start only points at the private chat.
        await state.clear()
        await _answer_private_only(
            message,
            bot_instance,
            "Halo! Untuk membuat atau membuka rumah, chat aku <b>pribadi</b> ya 👇",
        )
        return
    if user is not None and household is not None:
        await state.clear()
        await message.answer(
            f"Selamat datang kembali di <b>{household.name}</b> 👋\n\n" + commands_help(),
            reply_markup=main_menu(),
        )
        return

    await state.set_state(Setup.waiting_name)
    await message.answer(
        "Halo! Aku <b>Home Buddy</b> — pencatat keuangan rumah tangga. 👋\n\n"
        "Siapa nama rumahmu? Contoh: <i>Rumah Ayu</i> atau <i>Keluarga Budi</i>.\n\n"
        "Kalau kamu mau <b>gabung</b> ke rumah yang sudah ada, batalkan dengan /cancel lalu "
        "kirim <code>/join 123456</code> pakai kode dari pemiliknya.",
    )


@router.message(Setup.waiting_name, F.text, ~F.text.startswith("/"))
async def create_household(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    user: User | None,
    settings: Settings,
    bot_instance: object | None = None,
) -> None:
    if _is_group(message):
        await state.clear()
        await _answer_private_only(message, bot_instance)
        return
    if (message.text or "").startswith("/"):
        # A command is not a household name (/join, /cancel, /help have their own handlers).
        return
    if user is not None:
        # Already registered (e.g. pressed /start twice) — do not create a second household.
        await state.clear()
        await message.answer("Kamu sudah punya rumah. Ketik /help untuk melihat perintahnya.")
        return

    assert message.from_user is not None
    try:
        household, _owner = await create_household_for(
            session,
            telegram_id=message.from_user.id,
            display_name=display_name_of(message.from_user),
            username=message.from_user.username,
            name=message.text or "",
            currency=settings.default_currency,
            timezone=settings.default_timezone,
        )
    except HouseholdError as exc:
        await message.answer(f"⚠️ {exc}")
        return

    await state.clear()
    await message.answer(
        f"Rumah <b>{household.name}</b> siap! 🏠\n\n"
        f"Kamu jadi <b>pemilik</b> dan akun <b>Tunai</b> sudah dibuat.\n\n"
        "Langkah berikutnya:\n"
        "• /invite — buat kode 6 angka untuk pasangan/keluarga\n"
        "• Kirim foto struk atau tulis <i>makan siang 45rb</i>\n\n" + commands_help(),
        reply_markup=main_menu(),
    )


@router.message(Command("help"))
async def help_command(message: Message, user: User | None) -> None:
    if user is None:
        await message.answer(
            "Aku Home Buddy 👋\n\n"
            "• /start — buat rumah baru\n"
            "• /join &lt;kode&gt; — gabung ke rumah yang sudah ada"
        )
        return
    await message.answer(commands_help(), reply_markup=main_menu())


@router.callback_query(F.data == "help:show")
async def help_callback(callback: CallbackQuery) -> None:
    await callback.answer()
    if isinstance(callback.message, Message):
        await callback.message.answer(commands_help(), reply_markup=main_menu())


@router.message(Command("invite"))
async def invite(
    message: Message,
    session: AsyncSession,
    user: User | None,
    household: Household | None,
    bot_instance: object | None = None,
) -> None:
    if _is_group(message):
        await _answer_private_only(message, bot_instance)
        return
    if user is None or household is None:
        await message.answer("Buat rumah dulu dengan /start.")
        return
    if str(user.role) != "owner":
        await message.answer("Hanya pemilik rumah yang bisa membuat kode undangan.")
        return

    pending = await households_repo.create_invite(session, household_id=household.id)
    expires = human_date(to_local(pending.expires_at, household.timezone))
    await message.answer(
        f"Kode undangan rumah <b>{household.name}</b>:\n\n"
        f"<code>{pending.code}</code>\n\n"
        f"Berlaku 24 jam (sampai {expires}), sekali pakai.\n"
        f"Bagikan ke anggota keluargamu, lalu mereka kirim "
        f"<code>/join {pending.code}</code> ke bot ini."
    )


@router.message(Command("join"))
async def join(
    message: Message,
    command: CommandObject,
    session: AsyncSession,
    user: User | None,
    limiter: AttemptLimiter,
    state: FSMContext,
    bot_instance: object | None = None,
) -> None:
    if _is_group(message):
        await _answer_private_only(message, bot_instance)
        return
    assert message.from_user is not None
    # Joining by code abandons any half-finished "saya nama rumahmu?" setup.
    await state.clear()
    if not limiter.allow(message.from_user.id):
        await message.answer(
            "Terlalu banyak percobaan kode. Coba lagi dalam satu jam ya, "
            "atau minta kode baru ke pemilik rumah."
        )
        return

    if not command.args:
        await message.answer("Format: <code>/join 123456</code> (6 angka dari pemilik rumah).")
        return

    try:
        result = await join_household(
            session,
            code=command.args,
            telegram_id=message.from_user.id,
            display_name=display_name_of(message.from_user),
            username=message.from_user.username,
        )
    except HouseholdError as exc:
        await households_repo.note_failed_invite_attempt(session, command.args)
        await message.answer(f"⚠️ {exc}")
        return

    if result.already_member:
        await message.answer(f"Kamu sudah jadi anggota <b>{result.household.name}</b> 🙂")
        return

    await message.answer(
        f"Berhasil gabung ke <b>{result.household.name}</b> 🎉\n\n"
        "Semua catatan rumah ini sekarang bisa kamu lihat, dan pengeluaranmu ikut tercatat "
        "atas namamu.\n\n"
        "Mulai dengan kirim foto struk atau tulis <i>kopi 25rb</i>."
    )


@router.message(Command("members", "anggota"))
async def members(message: Message, session: AsyncSession, household: Household | None) -> None:
    if household is None:
        await message.answer("Kamu belum punya rumah. Ketik /start.")
        return

    rows = await members_overview(session, household)
    lines = [f"<b>Anggota {household.name}</b>", ""]
    for index, (name, role, handle) in enumerate(rows, start=1):
        suffix = f" {handle}" if handle else ""
        lines.append(f"{index}. {name}{suffix} — <i>{role}</i>")
    lines += ["", "Semua anggota bisa melihat dan mengoreksi catatan rumah ini."]
    await message.answer("\n".join(lines), reply_markup=main_menu())


@router.callback_query(F.data == "household:members")
async def members_callback(
    callback: CallbackQuery, session: AsyncSession, household: Household | None
) -> None:
    await callback.answer()
    if isinstance(callback.message, Message):
        await members(callback.message, session, household)


@router.message(Command("leave"))
async def leave(message: Message, household: Household | None) -> None:
    if household is None:
        await message.answer("Kamu belum punya rumah.")
        return
    await message.answer(
        f"Yakin mau keluar dari <b>{household.name}</b>?\n\n"
        "Kalau kamu anggota terakhir, rumah beserta catatannya ikut terhapus.",
        reply_markup=confirm_leave(),
    )


@router.callback_query(F.data == "leave:no")
async def leave_cancelled(callback: CallbackQuery) -> None:
    await callback.answer("Batal.")
    if isinstance(callback.message, Message):
        await callback.message.edit_text("Oke, tidak jadi keluar. 🙂")


@router.callback_query(F.data == "leave:yes")
async def leave_confirmed(
    callback: CallbackQuery, session: AsyncSession, user: User | None, household: Household | None
) -> None:
    await callback.answer()
    if user is None or household is None:
        return
    try:
        await leave_household(session, user)
    except HouseholdError as exc:
        if isinstance(callback.message, Message):
            await callback.message.edit_text(f"⚠️ {exc}")
        return
    if isinstance(callback.message, Message):
        await callback.message.edit_text(
            "Kamu sudah keluar. Kalau berubah pikiran, buat rumah baru dengan /start "
            "atau gabung lagi dengan /join &lt;kode&gt;."
        )


@router.message(Command("hubungkan"))
async def link_group(
    message: Message,
    session: AsyncSession,
    user: User | None,
    household: Household | None,
) -> None:
    """Link this group to the sender's household. Owner only; run inside the group."""
    if not _is_group(message):
        await message.answer(
            "Kirim /hubungkan di dalam <b>grup keluarga</b> yang ingin dihubungkan ke rumahmu."
        )
        return
    if user is None:
        await message.answer(
            "Kamu belum terdaftar di rumah mana pun.\n"
            "Buat rumah dulu dengan /start di chat pribadi dengan bot, lalu kirim /hubungkan lagi."
        )
        return
    if household is None:
        # An unlinked group: the middleware could not attach one, so load the sender's own.
        household = await session.get(Household, user.household_id)
    if household is None:  # pragma: no cover - a member always has a household
        await message.answer("Kamu belum punya rumah. Ketik /start di chat pribadi.")
        return
    if str(user.role) != "owner":
        await message.answer("Hanya pemilik rumah yang bisa menghubungkan grup.")
        return

    already = await households_repo.get_by_group_chat(session, message.chat.id)
    if already is not None and already.id == household.id:
        await message.answer(f"Grup ini sudah terhubung ke <b>{household.name}</b> ✅")
        return
    try:
        await households_repo.link_group(session, household, message.chat.id)
    except households_repo.GroupLinkError as exc:
        await message.answer(f"⚠️ {exc}")
        return

    await message.answer(
        f"Grup ini sekarang terhubung ke <b>{household.name}</b> ✅\n\n"
        "Laporan bulanan, pengingat tagihan, ringkasan mingguan dan pengingat harian akan dikirim "
        "ke grup ini.\n\n"
        "Di grup, catat pengeluaran dengan awalan <code>catat</code>, contoh: "
        "<code>catat makan siang 45rb</code>."
    )


@router.message(Command("lepas"))
async def unlink_group(
    message: Message,
    session: AsyncSession,
    user: User | None,
    household: Household | None,
) -> None:
    """Unlink this group (owner only). Reports go back to the owner's private chat."""
    if not _is_group(message):
        await message.answer("Kirim /lepas di dalam grup yang ingin dilepas.")
        return
    if user is None or household is None:
        await message.answer("Grup ini belum terhubung ke rumah mana pun.")
        return
    if str(user.role) != "owner":
        await message.answer("Hanya pemilik rumah yang bisa melepas grup.")
        return
    name = household.name
    await households_repo.unlink_group(session, household)
    await message.answer(
        f"Grup ini sudah dilepas dari <b>{name}</b>.\n"
        "Laporan dan pengingat kembali dikirim ke chat pribadi pemilik."
    )


@router.message(Command("pengingat"))
async def nudge_switch(
    message: Message,
    command: CommandObject,
    session: AsyncSession,
    household: Household | None,
) -> None:
    """ "Belum ada catatan hari ini" reminder: /pengingat, /pengingat nyala|mati."""
    reply = reply_kwargs(message)
    if household is None:
        await message.answer("Ketik /start dulu ya.", **reply)
        return
    args = (command.args or "").strip().lower()
    if not args:
        status = "nyala ✅" if household.daily_nudge else "mati ⛔"
        await message.answer(
            f"🔔 Pengingat harian (20:00): {status}\n\n"
            "Kalau belum ada catatan sama sekali hari itu, aku akan mengingatkan sekali.\n"
            "Ubah: <code>/pengingat nyala</code> atau <code>/pengingat mati</code>",
            **reply,
        )
        return
    if args in {"nyala", "hidup", "on", "ya"}:
        await households_repo.set_daily_nudge(session, household, True)
        await message.answer(
            "🔔 Pengingat harian <b>dinyalakan</b>. Kalau belum ada catatan hari itu, aku "
            "mengingatkan pukul 20:00.",
            **reply,
        )
        return
    if args in {"mati", "off", "tidak"}:
        await households_repo.set_daily_nudge(session, household, False)
        await message.answer("🔕 Pengingat harian <b>dimatikan</b>.", **reply)
        return
    await message.answer(
        "Format: <code>/pengingat nyala</code> atau <code>/pengingat mati</code>", **reply
    )


@router.message(Command("cancel"))
async def cancel(message: Message, state: FSMContext) -> None:
    current = await state.get_state()
    await state.clear()
    if current is None:
        await message.answer("Tidak ada yang sedang berjalan.")
        return
    await message.answer("Dibatalkan. Ketik /help kalau butuh daftar perintah.")
