"""The command menus published to Telegram: private and the shorter group menu."""

from __future__ import annotations

from finance_bot.main import COMMANDS, GROUP_COMMANDS

NEW_COMMANDS = {"tagihan", "cari", "belanja", "pengingat", "tahunan", "hubungkan", "lepas"}


def test_the_private_menu_lists_every_new_command() -> None:
    names = {command.command for command in COMMANDS}
    assert names >= NEW_COMMANDS
    assert {"start", "laporan", "join", "help"} <= names


def test_the_group_menu_is_shorter_and_has_no_private_only_setup() -> None:
    names = {command.command for command in GROUP_COMMANDS}
    assert len(GROUP_COMMANDS) < len(COMMANDS)
    assert {"laporan", "tagihan", "cari", "belanja", "hubungkan", "lepas"} <= names
    # household setup stays in private chat
    assert not ({"start", "join", "invite"} & names)


def test_every_command_has_a_description_and_no_duplicates() -> None:
    for menu in (COMMANDS, GROUP_COMMANDS):
        names = [command.command for command in menu]
        assert len(names) == len(set(names))
        assert all(command.description for command in menu)
