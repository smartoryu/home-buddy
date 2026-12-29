"""Alerting scripts for the Android host: hb-notify, hb-watchdog and hb-digest.

These are shell scripts that only ever run on a phone, so they are exercised here against a mock
Telegram API and stubs for the phone-only tools (``termux-battery-status``, ``sv``, ``psql`` …).
What matters most is *when* a message is sent: once per problem, not every two minutes, and not
silently lost when Telegram is unreachable.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs

import pytest

ANDROID = Path(__file__).resolve().parents[1] / "infra" / "android"

pytestmark = pytest.mark.skipif(
    shutil.which("jq") is None or shutil.which("sh") is None,
    reason="needs sh and jq",
)


class MockPhone:
    """A fake Telegram API + bot health endpoint, plus the stubs the scripts call."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.bin = root / "bin"
        self.state = root / "state"
        self.bin.mkdir()
        self.messages: list[dict[str, str]] = []
        self.ntfy: list[str] = []
        self.sv_calls: list[str] = []
        self.telegram_ok = True
        self.health_ok = True
        self.uptime = 1000.0
        self.sv_status = "run: bot: (pid 1) 5s"
        self._server = HTTPServer(("127.0.0.1", 0), self._handler())
        self.port = self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

        self.battery = {"temperature": 30.0, "plugged": "PLUGGED_AC", "percentage": 88}
        self.boot_id = root / "boot_id"
        self.boot_id.write_text("boot-A")
        self.bot_env = root / "bot.env"
        self.bot_env.write_text("TELEGRAM_BOT_TOKEN=123:SECRETTOKEN\nTELEGRAM_ADMIN_IDS=42,43\n")
        self.android_env = root / "android.env"
        self.write_env()
        self._write_stubs()

    # --- the mock server -----------------------------------------------------------------------
    def _handler(self) -> type[BaseHTTPRequestHandler]:
        phone = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args: object) -> None:
                pass

            def _send(self, code: int, body: str = "{}") -> None:
                self.send_response(code)
                self.end_headers()
                self.wfile.write(body.encode())

            def do_GET(self) -> None:
                if self.path == "/healthz":
                    if phone.health_ok:
                        body = json.dumps(
                            {"status": "ok", "database": True, "uptime_seconds": phone.uptime}
                        )
                        self._send(200, body)
                    else:
                        self._send(503, '{"status": "degraded"}')
                else:
                    self._send(404)

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", 0))
                raw = self.rfile.read(length).decode()
                if self.path.startswith("/bot123:SECRETTOKEN/sendMessage"):
                    if not phone.telegram_ok:
                        self._send(500)
                        return
                    fields = {k: v[0] for k, v in parse_qs(raw).items()}
                    phone.messages.append(fields)
                    self._send(200, '{"ok": true}')
                elif self.path.startswith("/ntfy-topic"):
                    phone.ntfy.append(raw)
                    self._send(200)
                else:
                    self._send(404)

        return Handler

    # --- configuration -------------------------------------------------------------------------
    def write_env(self, **extra: str) -> None:
        values = {
            "HEALTH_URL": f"http://127.0.0.1:{self.port}/healthz",
            "FAIL_THRESHOLD": "3",
            "MAX_TEMP_C": "45",
            "MIN_FREE_MB": "1",
            "REMIND_HOURS": "6",
        }
        values.update(extra)
        self.android_env.write_text("".join(f"{k}={v}\n" for k, v in values.items()))

    def _write_stubs(self) -> None:
        def stub(name: str, body: str) -> None:
            path = self.bin / name
            path.write_text("#!/bin/sh\n" + body)
            path.chmod(0o755)

        stub("termux-battery-status", f"cat {self.root}/battery.json\n")
        stub(
            "sv",
            f'if [ "$1" = status ]; then cat {self.root}/sv_status; '
            f'else echo "$*" >> {self.root}/sv_calls; fi\n',
        )
        stub("hb-notify", f'exec sh {ANDROID}/notify.sh "$@"\n')
        # macOS has no flock; CI's Linux does. A stub that always "gets" the lock is enough here.
        if shutil.which("flock") is None:
            stub("flock", "exit 0\n")
        if shutil.which("timeout") is None:
            stub("timeout", 'shift; exec "$@"\n')
        self.set_battery()
        self.set_sv("run: bot: (pid 1) 5s")

    def set_battery(self, **changes: object) -> None:
        self.battery.update(changes)
        (self.root / "battery.json").write_text(json.dumps(self.battery))

    def set_sv(self, status: str) -> None:
        (self.root / "sv_status").write_text(status + "\n")

    def restarts(self) -> list[str]:
        calls = self.root / "sv_calls"
        return calls.read_text().splitlines() if calls.exists() else []

    # --- running the scripts -------------------------------------------------------------------
    def env(self) -> dict[str, str]:
        return {
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "HOME": str(self.root / "home"),
            "PREFIX": str(self.root / "prefix"),
            "HB_ENV_FILE": str(self.android_env),
            "HB_BOT_ENV": str(self.bot_env),
            "HB_STATE_DIR": str(self.state),
            "HB_BIN_DIR": str(self.bin),
            "HB_BOOT_ID_FILE": str(self.boot_id),
            "HB_ROOTFS": str(self.root / "rootfs"),
            "TELEGRAM_API_BASE": f"http://127.0.0.1:{self.port}",
            "TZ": "Asia/Jakarta",
        }

    def run(self, script: str, *args: str) -> subprocess.CompletedProcess[str]:
        (self.root / "home").mkdir(exist_ok=True)
        return subprocess.run(
            ["sh", str(ANDROID / script), *args],
            env=self.env(),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    def watchdog(self) -> subprocess.CompletedProcess[str]:
        return self.run("watchdog.sh")

    def texts(self) -> list[str]:
        return [m["text"] for m in self.messages]

    def close(self) -> None:
        self._server.shutdown()


@pytest.fixture
def phone(tmp_path: Path) -> Iterator[MockPhone]:
    mock = MockPhone(tmp_path)
    yield mock
    mock.close()


# --- hb-notify ---------------------------------------------------------------------------------


def test_notify_sends_to_the_first_admin_id_using_the_bots_own_token(phone: MockPhone) -> None:
    result = phone.run("notify.sh", "hello there")

    assert result.returncode == 0, result.stderr
    assert phone.messages == [
        {"chat_id": "42", "text": "hello there", "disable_notification": "false"}
    ]


def test_notify_silent_flag_and_stdin(phone: MockPhone) -> None:
    result = subprocess.run(
        ["sh", str(ANDROID / "notify.sh"), "--silent"],
        input="from stdin\nsecond line",
        env=phone.env(),
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert phone.messages[0]["text"] == "from stdin\nsecond line"
    assert phone.messages[0]["disable_notification"] == "true"


def test_notify_does_not_leak_the_token_on_the_command_line(phone: MockPhone) -> None:
    """The token must travel via stdin to curl, never as an argument visible in `ps`."""
    script = (ANDROID / "notify.sh").read_text()
    assert "-K -" in script
    assert "curl" in script and "$TOKEN" in script
    for line in script.splitlines():
        if "curl" in line and not line.lstrip().startswith("#"):
            assert "$TOKEN" not in line, line


def test_notify_reports_failure_and_missing_configuration(phone: MockPhone) -> None:
    phone.telegram_ok = False
    assert phone.run("notify.sh", "x").returncode == 1

    phone.telegram_ok = True
    phone.bot_env.write_text("")
    assert phone.run("notify.sh", "x").returncode == 3


def test_notify_falls_back_to_ntfy_when_telegram_is_down(phone: MockPhone) -> None:
    phone.write_env(NTFY_TOPIC="ntfy-topic", NTFY_SERVER=f"http://127.0.0.1:{phone.port}")
    phone.telegram_ok = False

    assert phone.run("notify.sh", "ping").returncode == 0
    assert phone.ntfy == ["ping"]


# --- hb-watchdog: when a message is sent --------------------------------------------------------


def test_a_healthy_phone_says_nothing(phone: MockPhone) -> None:
    for _ in range(3):
        result = phone.watchdog()
        assert result.returncode == 0, result.stderr

    assert phone.messages == []
    assert phone.restarts() == []


def test_a_hot_battery_alerts_once_then_resolves_with_hysteresis(phone: MockPhone) -> None:
    phone.set_battery(temperature=50.0)
    phone.watchdog()
    phone.watchdog()
    phone.watchdog()
    assert len(phone.messages) == 1
    assert "hot" in phone.texts()[0] and phone.texts()[0].startswith("🔴")

    phone.set_battery(temperature=44.0)  # under the limit but not 3 degrees under
    phone.watchdog()
    assert len(phone.messages) == 1

    phone.set_battery(temperature=40.0)
    phone.watchdog()
    assert len(phone.messages) == 2
    assert phone.texts()[1].startswith("✅")
    phone.watchdog()
    assert len(phone.messages) == 2


def test_unplugging_the_charger_alerts_and_plugging_back_resolves(phone: MockPhone) -> None:
    phone.set_battery(plugged="UNPLUGGED", percentage=71)
    phone.watchdog()
    phone.watchdog()
    assert len(phone.messages) == 1
    assert "off the charger" in phone.texts()[0] and "71%" in phone.texts()[0]

    phone.set_battery(plugged="PLUGGED_AC")
    phone.watchdog()
    assert phone.texts()[-1].startswith("✅")
    assert len(phone.messages) == 2


def test_low_storage_alerts_and_resolves(phone: MockPhone) -> None:
    phone.write_env(MIN_FREE_MB="999999999")
    phone.watchdog()
    phone.watchdog()
    assert len(phone.messages) == 1 and "storage" in phone.texts()[0]

    phone.write_env(MIN_FREE_MB="1")
    phone.watchdog()
    assert phone.texts()[-1].startswith("✅") and len(phone.messages) == 2


def test_an_unhealthy_bot_is_restarted_after_the_threshold_and_reported_once(
    phone: MockPhone,
) -> None:
    phone.health_ok = False
    phone.watchdog()
    phone.watchdog()
    assert phone.restarts() == [] and phone.messages == []

    phone.watchdog()  # third failure in a row
    assert phone.restarts() == ["restart bot"]
    assert len(phone.messages) == 1 and "restarted automatically" in phone.texts()[0]

    for _ in range(3):  # still failing: restart again, but do not repeat the alert
        phone.watchdog()
    assert phone.restarts() == ["restart bot", "restart bot"]
    assert len(phone.messages) == 1

    phone.health_ok = True
    phone.uptime = 5.0  # the restart reset it; the watchdog's own restart must not be reported
    phone.watchdog()
    assert [t[:1] for t in phone.texts()] == ["🔴", "✅"]
    assert "healthy again" in phone.texts()[1]


def test_a_bot_stopped_on_purpose_is_reported_but_never_started(phone: MockPhone) -> None:
    phone.health_ok = False
    phone.set_sv("down: bot: 17s, normally up")
    for _ in range(3):
        phone.watchdog()

    assert phone.restarts() == []
    assert len(phone.messages) == 1 and "sv up bot" in phone.texts()[0]


def test_a_crash_that_runit_recovered_is_reported_without_the_watchdog_acting(
    phone: MockPhone,
) -> None:
    phone.uptime = 5000.0
    phone.watchdog()
    phone.uptime = 40.0  # the uptime went backwards: someone restarted it, not the watchdog
    phone.watchdog()

    assert phone.restarts() == []
    assert len(phone.messages) == 1 and "restarted on its own" in phone.texts()[0]
    phone.watchdog()  # the same process again: its start time has not changed
    assert len(phone.messages) == 1


def test_a_crash_of_a_young_bot_is_still_noticed(phone: MockPhone) -> None:
    """A crash loop restarts the bot within the 2-minute check interval, so its uptime never
    goes backwards between checks. The start time still changes."""
    now = int(time.time())
    phone.state.mkdir(exist_ok=True)
    # Last seen 120 s ago, when the process was 80 s old (started 200 s ago).
    (phone.state / "bot-start").write_text(f"{now - 200} {now - 120}\n")
    phone.uptime = 100.0  # a new process, started 100 s ago; its uptime (100) is above 80

    phone.watchdog()

    assert len(phone.messages) == 1 and "restarted on its own" in phone.texts()[0]


def test_a_planned_restart_marked_by_deploy_is_not_reported_as_a_crash(phone: MockPhone) -> None:
    phone.uptime = 5000.0
    phone.watchdog()
    phone.state.mkdir(exist_ok=True)
    (phone.state / "expect-restart").touch()
    phone.uptime = 20.0
    phone.watchdog()

    assert phone.messages == []
    assert not (phone.state / "expect-restart").exists()


def test_a_phone_reboot_is_reported_once(phone: MockPhone) -> None:
    phone.watchdog()
    phone.boot_id.write_text("boot-B")
    phone.watchdog()
    phone.watchdog()

    assert len(phone.messages) == 1 and "phone restarted" in phone.texts()[0]
    assert not any("restarted on its own" in t for t in phone.texts())


def test_a_message_that_could_not_be_delivered_is_retried_not_lost(phone: MockPhone) -> None:
    phone.set_battery(temperature=60.0)
    phone.telegram_ok = False
    phone.watchdog()
    phone.watchdog()
    assert phone.messages == []

    phone.telegram_ok = True
    phone.watchdog()
    assert len(phone.messages) == 1
    phone.watchdog()
    assert len(phone.messages) == 1


def test_a_lasting_problem_is_repeated_as_a_reminder_not_every_run(phone: MockPhone) -> None:
    phone.set_battery(temperature=60.0)
    phone.watchdog()
    assert len(phone.messages) == 1

    alert = phone.state / "alerts" / "battery-hot"
    since = int(time.time()) - 7 * 3600
    alert.write_text(f"{since} {since}\n")  # reported 7 hours ago
    phone.watchdog()
    phone.watchdog()

    assert len(phone.messages) == 2
    assert phone.texts()[1].startswith("🔴 Still:") and "7h" in phone.texts()[1]


def test_maintenance_mode_silences_everything(phone: MockPhone) -> None:
    phone.state.mkdir(exist_ok=True)
    (phone.state / "maintenance").touch()
    phone.set_battery(temperature=60.0, plugged="UNPLUGGED")
    phone.health_ok = False
    for _ in range(3):
        phone.watchdog()
    assert phone.messages == []

    (phone.state / "maintenance").unlink()
    phone.health_ok = True
    phone.watchdog()
    # The battery problem was never recorded as reported, so it is reported now.
    assert any("hot" in text for text in phone.texts())


def test_nothing_configured_is_quiet_and_does_not_loop(phone: MockPhone) -> None:
    phone.bot_env.write_text("")
    phone.set_battery(temperature=60.0)
    result = phone.watchdog()

    assert result.returncode == 0 and phone.messages == []


# --- hb-digest ---------------------------------------------------------------------------------


def _stub_database(phone: MockPhone) -> None:
    body = r"""
case "$*" in
  *"select 1"*) echo 1 ;;
  *"24 hours"*) echo "IDR|3|120000" ;;
  *"date_trunc"*) echo "IDR|8|1234567" ;;
  *pg_size_pretty*) echo "14 MB" ;;
esac
"""
    path = phone.bin / "psql"
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o755)
    free = phone.bin / "free"
    free.write_text("#!/bin/sh\necho 'Mem: 7468 4586 363 65 2500 2981'\n")
    free.chmod(0o755)


def test_the_daily_digest_summarises_the_day(phone: MockPhone) -> None:
    _stub_database(phone)
    phone.uptime = 2 * 86400 + 3 * 3600
    phone.state.mkdir(exist_ok=True)
    now = int(time.time())
    (phone.state / "events.log").write_text(
        f"{now - 100} watchdog-restart\n{now - 200} bot-restart\n{now - 300} bot-restart\n"
        f"{now - 5 * 86400} reboot\n"
    )

    result = phone.run("digest.sh", "--print")

    assert result.returncode == 0, result.stderr
    text = result.stdout
    assert "Bot: healthy, up 2d 3h" in text
    assert "1 automatic restart(s) by the watchdog, 2 crash(es), 0 phone reboot(s)" in text
    assert "3 tx, Rp 120.000" in text
    assert "8 tx, Rp 1.234.567" in text
    assert "Database: 14 MB" in text
    assert "88%, PLUGGED_AC" in text
    assert "Backups: NOT configured" in text
    assert "No open problems" in text


def test_the_digest_flags_a_sick_bot_and_open_problems(phone: MockPhone) -> None:
    _stub_database(phone)
    phone.health_ok = False
    (phone.state / "alerts").mkdir(parents=True)
    (phone.state / "alerts" / "battery-hot").write_text("1 1\n")

    text = phone.run("digest.sh", "--print").stdout

    assert "NOT HEALTHY" in text
    assert "Open problems: battery-hot" in text


def test_the_digest_is_sent_silently(phone: MockPhone) -> None:
    _stub_database(phone)

    assert phone.run("digest.sh").returncode == 0
    assert len(phone.messages) == 1
    assert phone.messages[0]["disable_notification"] == "true"
    assert "daily summary" in phone.messages[0]["text"]


# --- backups: staleness and the summary ---------------------------------------------------------


def _backup_seen(phone: MockPhone, hours_ago: float) -> None:
    phone.state.mkdir(exist_ok=True)
    (phone.state / "last-backup").write_text(str(int(time.time() - hours_ago * 3600)))


def test_a_backup_that_stopped_running_is_alerted_once_then_resolved(phone: MockPhone) -> None:
    phone.write_env(BACKUP_AGE_RECIPIENT="age1" + "q" * 58)
    _backup_seen(phone, 400)  # default alert is after 360 h (15 days), for bi-weekly backups
    phone.watchdog()
    phone.watchdog()
    assert len(phone.messages) == 1
    assert "No successful backup for 400 hours" in phone.texts()[0]

    _backup_seen(phone, 1)
    phone.watchdog()
    assert phone.texts()[-1].startswith("✅") and "up to date" in phone.texts()[-1]


def test_no_backup_alert_before_the_first_success_or_when_not_configured(phone: MockPhone) -> None:
    phone.write_env(BACKUP_AGE_RECIPIENT="age1" + "q" * 58)
    phone.watchdog()  # configured, but nothing has run yet: there is nothing to compare with
    assert phone.messages == []

    phone.write_env()  # not configured at all
    _backup_seen(phone, 500)
    phone.watchdog()
    assert phone.messages == []


def test_the_digest_reports_the_age_of_the_last_backup(phone: MockPhone) -> None:
    _stub_database(phone)
    phone.write_env(BACKUP_AGE_RECIPIENT="age1" + "q" * 58)

    assert "none has run yet" in phone.run("digest.sh", "--print").stdout

    _backup_seen(phone, 2)
    assert "Backups (Telegram): last OK 2h" in phone.run("digest.sh", "--print").stdout

    _backup_seen(phone, 400)
    text = phone.run("digest.sh", "--print").stdout
    assert "⚠️ Backups (Telegram)" in text and "OVERDUE" in text

    # 10 days is normal for a bi-weekly schedule: listed, not flagged.
    _backup_seen(phone, 10 * 24)
    assert "OVERDUE" not in phone.run("digest.sh", "--print").stdout


def test_the_digest_trims_logs_that_grew_too_big_and_keeps_the_newest_part(
    phone: MockPhone,
) -> None:
    _stub_database(phone)
    logs = phone.root / "home" / "logs"
    logs.mkdir(parents=True)
    (logs / "watchdog.log").write_text("old line\n" * 40000)  # ~360 KB
    (logs / "backup.log").write_text("small\n")
    phone.write_env(LOG_MAX_KB="100")

    result = phone.run("digest.sh", "--print")

    assert result.returncode == 0, result.stderr
    trimmed = (logs / "watchdog.log").read_text()
    assert len(trimmed.encode()) <= 50 * 1024 + 64
    assert trimmed.endswith("old line\n") and "old line" in trimmed
    assert (logs / "backup.log").read_text() == "small\n"  # below the limit: untouched
    assert not (logs / "watchdog.log.tmp").exists()
