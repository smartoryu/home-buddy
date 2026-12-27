"""hb-update-termux: upgrade Termux packages without leaving the bot broken.

Stubs stand in for the phone: ``pkg``, ``sv`` (which also switches the fake postgres and the fake
health endpoint on and off), ``pg_isready``, ``curl``, ``hb-backup`` and ``hb-notify``. What must
hold: the backup comes first and stops everything if it fails, the services are down while
packages change, they are always brought back, a partial upgrade is reported without hiding that
the bot is healthy, and maintenance mode is put back the way it was found.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

ANDROID = Path(__file__).resolve().parents[1] / "infra" / "android"

pytestmark = pytest.mark.skipif(shutil.which("sh") is None, reason="needs sh")


class Phone:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.bin = root / "bin"
        self.bin.mkdir()
        self.state = root / "state"
        self.state.mkdir()
        self.home = root / "home"
        (self.home / "logs").mkdir(parents=True)
        self.calls = root / "calls.log"
        self.calls.write_text("")
        self.messages: list[str] = []
        self.pg_ready = root / "pg_ready"
        self.pg_ready.touch()
        self.health_ok = root / "health_ok"
        self.health_ok.touch()
        self.bot_running = True
        self._stubs()

    def _stub(self, name: str, body: str) -> None:
        path = self.bin / name
        path.write_text("#!/bin/sh\n" + body)
        path.chmod(0o755)

    def _stubs(self) -> None:
        r = self.root
        self._stub("sleep", "exit 0\n")  # no waiting in tests
        self._stub(
            "pkg",
            f'echo "pkg $*" >> {self.calls}\nexit "$(cat {r}/pkg_rc 2>/dev/null || echo 0)"\n',
        )
        self._stub(
            "pg_isready",
            f"[ -f {self.pg_ready} ] && exit 0 || exit 2\n",
        )
        # Same spacing as the bot's real /healthz (aiohttp json_response): a stub without the
        # spaces once hid a bug where the script required "status":"ok" with none.
        healthy = (
            '{"status": "ok", "database": true, "telegram": true, '
            '"uptime_seconds": 12.5, "version": "0.1.0"}'
        )
        self._stub(
            "curl",
            f"if [ -f {self.health_ok} ]; then echo '{healthy}'; exit 0; fi\nexit 7\n",
        )
        self._stub(
            "sv",
            f'echo "sv $*" >> {self.calls}\n'
            'case "$1 $2" in\n'
            f'  "down postgres") rm -f {self.pg_ready} ;;\n'
            f'  "up postgres") touch {self.pg_ready} ;;\n'
            f'  "down bot") rm -f {self.health_ok} ;;\n'
            f'  "up bot") [ -f {r}/bot_stays_down ] || touch {self.health_ok} ;;\n'
            '  "status bot") echo "run: bot: (pid 1) 3s" ;;\n'
            "esac\nexit 0\n",
        )
        self._stub(
            "hb-backup",
            f'echo "hb-backup" >> {self.calls}\n'
            f'exit "$(cat {r}/backup_rc 2>/dev/null || echo 0)"\n',
        )
        self._stub(
            "hb-notify",
            f'echo "$*" >> {r}/messages.txt\n',
        )

    def set(
        self,
        pkg_rc: int = 0,
        backup_rc: int = 0,
        bot_stays_down: bool = False,
    ) -> None:
        (self.root / "pkg_rc").write_text(str(pkg_rc))
        (self.root / "backup_rc").write_text(str(backup_rc))
        self.bot_running = not bot_stays_down
        if bot_stays_down:
            (self.root / "bot_stays_down").touch()
        elif (self.root / "bot_stays_down").exists():
            (self.root / "bot_stays_down").unlink()

    def run(self, *args: str) -> subprocess.CompletedProcess[str]:
        env = {
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "HOME": str(self.home),
            "HB_STATE_DIR": str(self.state),
            "HB_BIN_DIR": str(self.bin),
            "HB_NOTIFY": str(self.bin / "hb-notify"),
            "HB_UPDATE_LOG": str(self.home / "logs" / "termux-update.log"),
            "HEALTH_URL": "http://127.0.0.1:1/healthz",
        }
        return subprocess.run(
            ["sh", str(ANDROID / "update-termux.sh"), *args],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    def log(self) -> list[str]:
        return self.calls.read_text().splitlines()

    def sent(self) -> str:
        p = self.root / "messages.txt"
        return p.read_text() if p.exists() else ""


@pytest.fixture
def phone(tmp_path: Path) -> Iterator[Phone]:
    p = Phone(tmp_path)
    yield p
    if p.health_ok.exists():
        p.health_ok.unlink()


def test_the_happy_path_upgrades_in_the_right_order(phone: Phone) -> None:
    result = phone.run()

    assert result.returncode == 0, result.stdout + result.stderr
    calls = phone.log()
    order = [
        "hb-backup",
        "sv down bot",
        "sv down postgres",
        "pkg update -y",
        "pkg upgrade -y -o Dpkg::Options::=--force-confnew",
        "sv up postgres",
        "sv up bot",
    ]
    positions = [calls.index(c) for c in order]
    assert positions == sorted(positions), calls
    assert "Termux packages updated" in phone.sent()
    assert not (phone.state / "maintenance").exists()  # put back the way it was found
    assert (phone.home / "logs" / "termux-update.log").exists()
    assert "run: bot" in result.stdout  # its final state is shown


def test_a_failed_backup_stops_everything_before_any_package_changes(phone: Phone) -> None:
    phone.set(backup_rc=2)
    result = phone.run()

    assert result.returncode == 1
    calls = phone.log()
    assert "hb-backup" in calls
    assert not any(c.startswith("pkg ") for c in calls)
    assert "sv down bot" not in calls
    assert (phone.health_ok).exists()  # the bot was never touched
    assert not (phone.state / "maintenance").exists()
    assert "backup failed" in result.stdout


def test_no_backup_skips_it(phone: Phone) -> None:
    result = phone.run("--no-backup")

    assert (
        result.returncode == 0
        and "hb-backup" not in phone.log()
        and "hb-backup" not in phone.sent()
    )


def test_the_sshd_service_is_never_touched(phone: Phone) -> None:
    phone.run()
    assert not any("sshd" in c for c in phone.log())


def test_a_partial_upgrade_is_reported_but_the_bot_is_brought_back(phone: Phone) -> None:
    phone.set(pkg_rc=100)
    result = phone.run()

    assert result.returncode == 1
    assert "only partly upgraded" in phone.sent() and "healthy again" in phone.sent()
    assert phone.health_ok.exists()  # restarted anyway
    assert "sv up bot" in phone.log()


def test_a_database_that_does_not_come_back_is_reported(phone: Phone) -> None:
    # pkg upgrade succeeds, but postgres never becomes ready afterwards.
    (phone.root / "pkg_rc").write_text("0")
    phone._stub(
        "pg_isready",
        f"[ -f {phone.root}/break_pg ] && exit 2\n[ -f {phone.pg_ready} ] && exit 0 || exit 2\n",
    )
    (phone.root / "break_pg").touch()
    result = phone.run()

    assert result.returncode == 1
    assert "postgres did not come back" in result.stdout
    assert "postgres did not come back" in phone.sent()
    assert not (phone.state / "maintenance").exists()


def test_a_bot_that_stays_unhealthy_is_reported(phone: Phone) -> None:
    phone.set(bot_stays_down=True)
    result = phone.run()

    assert result.returncode == 1
    assert "did not come back healthy" in phone.sent()
    assert "~/logs/bot/current" in phone.sent()  # tells you where to look


def test_an_existing_maintenance_flag_is_left_in_place(phone: Phone) -> None:
    (phone.state / "maintenance").touch()
    assert phone.run().returncode == 0

    assert (phone.state / "maintenance").exists()  # the user's own flag, not ours to remove
