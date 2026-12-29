"""hb-backup and hb-restore-drill: encrypted backups to Telegram, and proof they restore.

The scripts run against a mock Telegram API (which captures the uploaded file) and stubs for the
phone's tools (``pg_dump``, ``age``, ``psql`` …). The encryption stub is deliberately lossy-looking
(a header plus ROT13) so a test can assert the plaintext never reaches the upload. That the
*real* ``age`` round-trips was checked on the phone itself, not here.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs

import pytest

ANDROID = Path(__file__).resolve().parents[1] / "infra" / "android"
PUBKEY = "age1" + "q" * 58
PUBKEY_2 = "age1" + "p" * 58
PLAINTEXT = b"PLAINTEXT-SECRET-LEDGER-DATA"

pytestmark = pytest.mark.skipif(shutil.which("python3") is None, reason="needs python3")

PSQL_STUB = r"""#!/usr/bin/env python3
import json, os, sys

state = json.load(open(os.environ["STUB_STATE"]))
args = sys.argv[1:]
db = sql = None
i = 0
while i < len(args):
    if args[i] == "-d":
        db = args[i + 1]; i += 2
    elif args[i] == "-c":
        sql = args[i + 1]; i += 2
    elif args[i] in ("-h", "-p", "-U"):
        i += 2
    else:
        i += 1
with open(os.environ["STUB_LOG"], "a") as log:
    log.write(f"psql db={db} sql={sql}\n")
scratch = os.environ.get("HB_SCRATCH_DB", "hb_restore_test")
if sql.startswith(("drop database", "create database")):
    sys.exit(0)
if "from pg_tables" in sql:
    print("\n".join(state["tables"])); sys.exit(0)
if "alembic_version" in sql:
    print(state["version_scratch" if db == scratch else "version_live"]); sys.exit(0)
if sql.startswith("select count(*)"):
    table = sql.split('"')[1]
    counts = state["scratch" if db == scratch else "live"]
    if table not in counts:
        sys.exit(1)
    print(counts[table]); sys.exit(0)
sys.exit(1)
"""

AGE_STUB = r"""#!/usr/bin/env python3
import codecs, os, sys

args = sys.argv[1:]
decrypt = "-d" in args
out = recipients = identity = src = None
recipients = []
i = 0
while i < len(args):
    if args[i] == "-o":
        out = args[i + 1]; i += 2
    elif args[i] == "-r":
        recipients.append(args[i + 1]); i += 2
    elif args[i] == "-i":
        identity = args[i + 1]; i += 2
    elif args[i] == "-d":
        i += 1
    else:
        src = args[i]; i += 1
with open(os.environ["STUB_LOG"], "a") as log:
    log.write("age " + " ".join(sys.argv[1:]) + "\n")
data = open(src, "rb").read().decode("latin-1")
header = "age-encryption.org/v1\n"
if decrypt:
    if not os.path.exists(identity) or not data.startswith(header):
        sys.exit(1)
    open(out, "wb").write(codecs.encode(data[len(header):], "rot13").encode("latin-1"))
else:
    open(out, "wb").write((header + codecs.encode(data, "rot13")).encode("latin-1"))
"""


class Phone:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.bin = root / "bin"
        self.bin.mkdir()
        (root / "home").mkdir()
        (root / "state").mkdir()
        self.documents: list[bytes] = []
        self.messages: list[dict[str, str]] = []
        self.telegram_ok = True
        self.log = root / "stub.log"
        self.log.write_text("")
        self.state_json = root / "stub_state.json"
        self.set_db(
            tables=["accounts", "transactions"],
            live={"accounts": 1, "transactions": 8},
            scratch={"accounts": 1, "transactions": 8},
        )
        self._server = HTTPServer(("127.0.0.1", 0), self._handler())
        self.port = self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

        self.bot_env = root / "bot.env"
        self.bot_env.write_text("TELEGRAM_BOT_TOKEN=123:SECRETTOKEN\nTELEGRAM_ADMIN_IDS=42\n")
        self.android_env = root / "android.env"
        self.write_env()
        self.rootfs = root / "rootfs"
        (self.rootfs / "opt" / "home-buddy" / "infra").mkdir(parents=True)
        self._stubs()

    def write_env(self, **values: str) -> None:
        defaults = {"PGDATABASE": "homebuddy", "BACKUP_AGE_RECIPIENT": PUBKEY}
        defaults.update(values)
        self.android_env.write_text("".join(f"{k}={v}\n" for k, v in defaults.items()))

    def set_db(self, **state: object) -> None:
        base = {"version_live": "0002", "version_scratch": "0002"}
        if self.state_json.exists():
            base.update(json.loads(self.state_json.read_text()))
        base.update(state)
        self.state_json.write_text(json.dumps(base))

    def _stub(self, name: str, body: str, python: bool = False) -> None:
        path = self.bin / name
        path.write_text(body if python else "#!/bin/sh\n" + body)
        path.chmod(0o755)

    def _stubs(self) -> None:
        r = self.root
        self._stub(
            "pg_dump",
            f"[ -f {r}/dump_fail ] && exit 1\n"
            'for a; do case "$a" in --file=*) out="${a#--file=}";; esac; done\n'
            f'printf "PGDMP\\n{PLAINTEXT.decode()}\\n" > "$out"\n'
            f'echo "pg_dump" >> {self.log}\n',
        )
        self._stub(
            "pg_restore",
            'for a; do f="$a"; case "$a" in --list) list=1;; esac; done\n'
            'if [ -n "${list:-}" ]; then head -c 5 "$f" | grep -q PGDMP || exit 1; exit 0; fi\n'
            f'echo "pg_restore $*" >> {self.log}\n'
            f'[ -f {r}/restore_fail ] && {{ echo "boom: relation exists" >&2; exit 1; }}\n'
            "exit 0\n",
        )
        self._stub("age", AGE_STUB, python=True)
        self._stub("psql", PSQL_STUB, python=True)
        self._stub("hb-notify", f'exec sh {ANDROID}/notify.sh "$@"\n')
        if shutil.which("sha256sum") is None:
            self._stub("sha256sum", 'exec shasum -a 256 "$@"\n')
        restic = self.rootfs_script()
        restic.write_text(
            f"#!/bin/sh\necho restic >> {self.log}\n"
            f'exit "$(cat {r}/restic_rc 2>/dev/null || echo 0)"\n'
        )

    def rootfs_script(self) -> Path:
        return Path(self.root) / "rootfs" / "opt" / "home-buddy" / "infra" / "backup.sh"

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        phone = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args: object) -> None:
                pass

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(length)
                ok = phone.telegram_ok and self.path.startswith("/bot123:SECRETTOKEN/")
                if ok and self.path.endswith("/sendDocument"):
                    phone.documents.append(body)
                elif ok and self.path.endswith("/sendMessage"):
                    phone.messages.append({k: v[0] for k, v in parse_qs(body.decode()).items()})
                self.send_response(200 if ok else 500)
                self.end_headers()
                self.wfile.write(b'{"ok": true}')

        return Handler

    def env(self) -> dict[str, str]:
        return {
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "HOME": str(self.root / "home"),
            "PREFIX": str(self.root / "prefix"),
            "HB_ENV_FILE": str(self.android_env),
            "HB_BOT_ENV": str(self.bot_env),
            "HB_STATE_DIR": str(self.root / "state"),
            "HB_BIN_DIR": str(self.bin),
            "HB_ROOTFS": str(self.rootfs),
            "TELEGRAM_API_BASE": f"http://127.0.0.1:{self.port}",
            "STUB_STATE": str(self.state_json),
            "STUB_LOG": str(self.log),
        }

    def run(
        self, script: str, *args: str, extra_env: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        env = self.env() | (extra_env or {})
        return subprocess.run(
            ["sh", str(ANDROID / script), *args],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
            stdin=subprocess.DEVNULL,
        )

    def backup(self, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
        return self.run("backup.sh", *args, extra_env=env)

    def texts(self) -> list[str]:
        return [m["text"] for m in self.messages]

    def log_lines(self) -> list[str]:
        return self.log.read_text().splitlines()

    def backup_dir_files(self) -> list[str]:
        d = self.root / "home" / "backups"
        return sorted(p.name for p in d.iterdir()) if d.exists() else []

    def last_backup(self) -> Path:
        return self.root / "state" / "last-backup"

    def close(self) -> None:
        self._server.shutdown()


@pytest.fixture
def phone(tmp_path: Path) -> Iterator[Phone]:
    mock = Phone(tmp_path)
    yield mock
    mock.close()


# --- hb-notify --document ------------------------------------------------------------------------


def test_notify_document_uploads_the_file_without_waiting_on_stdin(phone: Phone) -> None:
    f = phone.root / "x.bin"
    f.write_bytes(b"hello-file")
    proc = subprocess.Popen(
        ["sh", str(ANDROID / "notify.sh"), "--document", str(f)],
        env=phone.env(),
        stdin=subprocess.PIPE,  # never written to nor closed: reading it would hang
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        proc.wait(timeout=20)
    finally:
        if proc.stdin:
            proc.stdin.close()
    assert proc.returncode == 0
    assert len(phone.documents) == 1 and b"hello-file" in phone.documents[0]


def test_notify_document_rejects_a_missing_file(phone: Phone) -> None:
    result = phone.run("notify.sh", "--document", str(phone.root / "nope"))
    assert result.returncode == 2 and phone.documents == []


# --- hb-backup: the Telegram destination --------------------------------------------------------


def test_nothing_configured_does_nothing_and_leaves_no_dump(phone: Phone) -> None:
    phone.write_env(BACKUP_AGE_RECIPIENT="")
    result = phone.backup()

    assert result.returncode == 0
    assert "nothing to do" in result.stdout
    assert phone.documents == [] and phone.messages == []
    assert phone.backup_dir_files() == [] and "pg_dump" not in phone.log_lines()


def test_an_encrypted_backup_reaches_telegram_and_the_plaintext_does_not(phone: Phone) -> None:
    result = phone.backup()

    assert result.returncode == 0, result.stdout + result.stderr
    assert len(phone.documents) == 1
    body = phone.documents[0]
    assert b'filename="homebuddy-' in body and b".dump.age" in body
    assert b"age-encryption.org/v1" in body
    assert PLAINTEXT not in body  # the point of the whole exercise
    assert b"disable_notification" in body and b"true" in body
    assert b"backup" in body and b"only your private key opens it" in body
    assert any(line.startswith("age ") and f"-r {PUBKEY}" in line for line in phone.log_lines())
    assert phone.last_backup().exists()
    assert phone.backup_dir_files() == []  # no dump, encrypted or not, left behind
    assert phone.messages == []


def test_several_recipients_can_all_open_the_backup(phone: Phone) -> None:
    phone.write_env(BACKUP_AGE_RECIPIENT=f"{PUBKEY},{PUBKEY_2}")
    assert phone.backup().returncode == 0

    age = next(line for line in phone.log_lines() if line.startswith("age "))
    assert f"-r {PUBKEY}" in age and f"-r {PUBKEY_2}" in age


def test_a_private_key_pasted_by_mistake_is_refused_and_never_echoed(phone: Phone) -> None:
    secret = "AGE-SECRET-KEY-1" + "Q" * 40
    phone.write_env(BACKUP_AGE_RECIPIENT=secret)
    result = phone.backup()

    assert result.returncode == 1
    assert "pg_dump" not in phone.log_lines() and phone.documents == []
    assert phone.last_backup().exists() is False
    shown = result.stdout + result.stderr + " ".join(phone.texts())
    assert secret not in shown and "PRIVATE key" in shown
    assert len(phone.messages) == 1  # you are told


def test_a_failed_dump_is_reported_and_nothing_is_sent(phone: Phone) -> None:
    (phone.root / "dump_fail").touch()
    result = phone.backup()

    assert result.returncode == 1
    assert phone.documents == [] and not phone.last_backup().exists()
    assert len(phone.messages) == 1 and "pg_dump failed" in phone.texts()[0]


def test_an_unreadable_dump_is_not_sent_as_a_backup(phone: Phone) -> None:
    # A stub that produces a file pg_restore --list rejects.
    phone._stub(
        "pg_dump",
        'for a; do case "$a" in --file=*) out="${a#--file=}";; esac; done\necho junk > "$out"\n',
    )
    result = phone.backup()

    assert result.returncode == 1 and phone.documents == []
    assert "empty or unreadable" in phone.texts()[0]


def test_telegram_being_down_fails_loudly_and_cleans_up(phone: Phone) -> None:
    phone.telegram_ok = False
    result = phone.backup()

    assert result.returncode == 2
    assert not phone.last_backup().exists() and phone.backup_dir_files() == []


def test_an_oversize_backup_is_refused_before_uploading(phone: Phone) -> None:
    result = phone.backup(BACKUP_MAX_BYTES="10")

    assert result.returncode == 2 and phone.documents == []
    assert "over Telegram's limit" in result.stdout


def test_keep_leaves_the_encrypted_file_and_prints_where(phone: Phone) -> None:
    result = phone.backup("--keep")

    assert result.returncode == 0
    kept = [n for n in phone.backup_dir_files() if n.endswith(".dump.age")]
    assert len(kept) == 1 and f"kept: {phone.root}/home/backups/{kept[0]}" in result.stdout
    assert not any(n.endswith(".dump") for n in phone.backup_dir_files())


# --- hb-backup: the restic destination, alone and together ---------------------------------------


def test_the_restic_destination_still_works_and_counts_as_a_success(phone: Phone) -> None:
    phone.write_env(BACKUP_AGE_RECIPIENT="", RESTIC_REPOSITORY="b2:bucket:path")
    result = phone.backup()

    assert result.returncode == 0, result.stdout + result.stderr
    assert "restic" in phone.log_lines() and phone.documents == []
    assert phone.last_backup().exists()


def test_a_failing_restic_upload_is_reported(phone: Phone) -> None:
    phone.write_env(BACKUP_AGE_RECIPIENT="", RESTIC_REPOSITORY="b2:bucket:path")
    (phone.root / "restic_rc").write_text("2")
    result = phone.backup()

    assert result.returncode == 2 and not phone.last_backup().exists()
    assert "restic backup failed" in phone.texts()[0]


def test_with_both_a_failure_of_one_is_reported_but_the_other_still_ran(phone: Phone) -> None:
    phone.write_env(BACKUP_AGE_RECIPIENT=PUBKEY, RESTIC_REPOSITORY="b2:bucket:path")
    phone.telegram_ok = False
    result = phone.backup()

    assert result.returncode == 2
    assert "restic" in phone.log_lines()  # the second copy was still taken
    assert phone.last_backup().exists()


# --- hb-restore-drill ---------------------------------------------------------------------------


def _dump_file(phone: Phone, name: str = "backup.dump") -> Path:
    path = phone.root / name
    path.write_bytes(b"PGDMP\n" + PLAINTEXT)
    return path


def drill(phone: Phone, *args: str) -> subprocess.CompletedProcess[str]:
    return phone.run("restore.sh", *args)


def test_a_good_backup_restores_and_matches_the_live_database(phone: Phone) -> None:
    result = drill(phone, str(_dump_file(phone)))

    assert result.returncode == 0, result.stdout + result.stderr
    assert "accounts" in result.stdout and "transactions" in result.stdout
    assert "RESULT: OK, all 2 tables restored and every row count matches" in result.stdout
    drops = [line for line in phone.log_lines() if "drop database" in line]
    assert len(drops) == 2  # once before restoring, once when finished: nothing is left behind


def test_rows_added_after_the_backup_are_shown_but_are_not_a_failure(phone: Phone) -> None:
    phone.set_db(live={"accounts": 1, "transactions": 11})
    result = drill(phone, str(_dump_file(phone)))

    assert result.returncode == 0
    assert "differs" in result.stdout and "1 differ from the live database" in result.stdout


def test_a_table_missing_from_the_backup_is_a_failure(phone: Phone) -> None:
    phone.set_db(scratch={"accounts": 1})
    result = drill(phone, str(_dump_file(phone)))

    assert result.returncode == 1
    assert "MISSING" in result.stdout and "FAILED" in result.stderr


def test_a_restore_error_is_a_failure_with_the_reason(phone: Phone) -> None:
    (phone.root / "restore_fail").touch()
    result = drill(phone, str(_dump_file(phone)))

    assert result.returncode == 1 and "RESTORE FAILED" in result.stderr
    assert "relation exists" in result.stderr


def test_a_file_that_is_not_a_backup_is_refused(phone: Phone) -> None:
    junk = phone.root / "junk.dump"
    junk.write_text("not a dump")
    result = drill(phone, str(junk))

    assert result.returncode == 1 and "not a valid PostgreSQL archive" in result.stderr
    assert not any("create database" in line for line in phone.log_lines())


def test_an_encrypted_backup_needs_a_key_and_decrypts_with_one(phone: Phone) -> None:
    assert phone.backup("--keep").returncode == 0
    encrypted = next(
        phone.root / "home" / "backups" / n
        for n in phone.backup_dir_files()
        if n.endswith(".dump.age")
    )

    assert drill(phone, str(encrypted)).returncode == 2

    key = phone.root / "key.txt"
    key.write_text("AGE-SECRET-KEY-FAKE\n")
    result = drill(phone, str(encrypted), "--identity", str(key))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "RESULT: OK" in result.stdout

    wrong = drill(phone, str(encrypted), "--identity", str(phone.root / "missing.txt"))
    assert wrong.returncode == 1 and "could not decrypt" in wrong.stderr


def test_keep_leaves_the_scratch_database(phone: Phone) -> None:
    result = drill(phone, str(_dump_file(phone)), "--keep")

    assert result.returncode == 0 and "scratch database kept" in result.stdout
    assert len([line for line in phone.log_lines() if "drop database" in line]) == 1


def test_a_different_schema_version_is_called_out(phone: Phone) -> None:
    phone.set_db(version_scratch="0001")
    result = drill(phone, str(_dump_file(phone)))

    assert result.returncode == 0
    assert "schema version: backup 0001, live 0002" in result.stdout
    assert "schema version differs" in result.stdout


# --- hb-set-backup-key --------------------------------------------------------------------------


def _recipient(phone: Phone) -> str:
    for line in phone.android_env.read_text().splitlines():
        if line.startswith("BACKUP_AGE_RECIPIENT="):
            return line.split("=", 1)[1]
    return "<missing>"


def test_a_public_key_is_saved_and_replaces_the_old_one(phone: Phone) -> None:
    phone.write_env(PGDATABASE="homebuddy", BACKUP_AGE_RECIPIENT=PUBKEY_2)
    result = phone.run("set-backup-key.sh", PUBKEY)

    assert result.returncode == 0, result.stderr
    assert _recipient(phone) == PUBKEY
    assert phone.android_env.read_text().count("BACKUP_AGE_RECIPIENT=") == 1
    assert "PGDATABASE=homebuddy" in phone.android_env.read_text()  # nothing else was lost
    assert oct(phone.android_env.stat().st_mode & 0o777) == "0o600"


def test_two_public_keys_are_accepted(phone: Phone) -> None:
    assert phone.run("set-backup-key.sh", f"{PUBKEY},{PUBKEY_2}").returncode == 0
    assert _recipient(phone) == f"{PUBKEY},{PUBKEY_2}"


def test_a_private_key_is_refused_and_never_printed(phone: Phone) -> None:
    secret = "AGE-SECRET-KEY-1" + "Q" * 50
    before = phone.android_env.read_text()
    result = phone.run("set-backup-key.sh", secret)

    assert result.returncode == 1 and "PRIVATE key" in result.stderr
    assert secret not in result.stdout + result.stderr
    assert phone.android_env.read_text() == before


def test_garbage_and_a_good_key_next_to_a_bad_one_are_refused(phone: Phone) -> None:
    before = phone.android_env.read_text()
    for bad in ("hello", "age1short", f"{PUBKEY},notakey"):
        assert phone.run("set-backup-key.sh", bad).returncode == 1, bad
    assert phone.android_env.read_text() == before


def test_showing_and_removing_the_key(phone: Phone) -> None:
    shown = phone.run("set-backup-key.sh").stdout
    assert "key 1:" in shown and PUBKEY not in shown  # only a recognisable fragment

    assert phone.run("set-backup-key.sh", "--remove").returncode == 0
    assert _recipient(phone) == ""
    assert "Telegram backups are off" in phone.run("set-backup-key.sh").stdout


# --- bi-weekly schedule: the cron runs daily, the gate decides --------------------------------


def _last_success_hours_ago(phone: Phone, hours: float) -> None:
    import time

    state = phone.root / "state"
    state.mkdir(exist_ok=True)
    (state / "last-backup").write_text(str(int(time.time() - hours * 3600)))


def test_a_scheduled_run_with_no_success_yet_does_a_backup(phone: Phone) -> None:
    result = phone.backup("--scheduled")
    assert result.returncode == 0, result.stdout + result.stderr
    assert len(phone.documents) == 1 and phone.last_backup().exists()


def test_a_scheduled_run_skips_until_14_days_have_passed(phone: Phone) -> None:
    _last_success_hours_ago(phone, 24 * 13 + 23)  # not yet 14 days
    skipped = phone.backup("--scheduled")

    assert skipped.returncode == 0
    assert "not due yet" in skipped.stdout
    assert phone.documents == [] and "pg_dump" not in phone.log_lines()

    _last_success_hours_ago(phone, 24 * 14 + 1)  # due again
    due = phone.backup("--scheduled")
    assert due.returncode == 0 and len(phone.documents) == 1


def test_a_manual_run_always_goes_even_after_a_recent_backup(phone: Phone) -> None:
    _last_success_hours_ago(phone, 1)
    result = phone.backup()
    assert result.returncode == 0 and len(phone.documents) == 1


def test_the_interval_is_configurable(phone: Phone) -> None:
    _last_success_hours_ago(phone, 8 * 24)
    assert phone.backup("--scheduled").returncode == 0
    assert phone.documents == []  # default 14 days: not due after 8

    forced = phone.backup("--scheduled", BACKUP_MIN_INTERVAL_HOURS="168")  # weekly
    assert forced.returncode == 0 and len(phone.documents) == 1


def test_an_unknown_option_is_a_usage_error(phone: Phone) -> None:
    assert phone.backup("--nonsense").returncode == 2
