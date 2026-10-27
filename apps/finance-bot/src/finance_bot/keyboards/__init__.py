"""Keyboards.

Callback data is namespaced ``area:action:argument`` so one router can own a whole flow without
string archaeology later.
"""

from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup


def confirm_leave() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Ya, keluar", callback_data="leave:yes"),
                InlineKeyboardButton(text="Batal", callback_data="leave:no"),
            ]
        ]
    )


def main_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📊 Laporan bulan ini", callback_data="report:now"),
                InlineKeyboardButton(text="👥 Anggota", callback_data="household:members"),
            ],
            [InlineKeyboardButton(text="❓ Bantuan", callback_data="help:show")],
        ]
    )


def commands_help() -> str:
    return (
        "<b>Yang bisa kamu lakukan</b>\n\n"
        "📸 Kirim <b>foto struk</b> — aku baca nominal, tanggal dan tokonya.\n"
        "💬 Atau tulis biasa: <i>makan siang 45rb di sate taichan</i>\n\n"
        "<b>Perintah</b>\n"
        "/laporan [YYYY-MM] — rekap bulan (default bulan ini)\n"
        "/export [YYYY-MM] — unduh CSV bulan itu\n"
        "/anggaran — atur batas belanja per kategori\n"
        "/riwayat — transaksi terakhir\n"
        "/undo — batalkan transaksi terakhirmu\n"
        "/anggota — siapa saja di rumah ini\n"
        "/invite — buat kode undangan 6 angka\n"
        "/join &lt;kode&gt; — gabung ke rumah lain\n"
        "/help — pesan ini"
    )
