"""hb-set-ai-key: put an AI provider key into the bot's .env, safely.

Runs the shell script against a mock provider (``GET /models``) and a stub ``sv``. The things that
must hold: a rejected key never reaches .env, other settings survive the rewrite, the file stays
private, and the key never appears in output.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "infra" / "android" / "set-ai-key.sh"
GOOD = "fake-good-key-aaaaaaaaaaaa"
OTHER = "fake-other-key-bbbbbbbbbbb"

pytestmark = pytest.mark.skipif(shutil.which("jq") is None, reason="needs jq")


class Phone:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.bin = root / "bin"
        self.bin.mkdir()
        self.auth_seen: list[str] = []
        self.paths: list[str] = []
        self.models = ["deepseek-flash", "other-model"]
        self.health_ok = True
        self.startup_log = "polling as @bot\n"
        server = HTTPServer(("127.0.0.1", 0), self._handler())
        self.port = server.server_address[1]
        self._server = server
        threading.Thread(target=server.serve_forever, daemon=True).start()

        self.env_file = root / "repo" / ".env"
        self.env_file.parent.mkdir()
        self.env_file.write_text(
            "TELEGRAM_BOT_TOKEN=123:abc\nDATABASE_URL=postgresql+psycopg://u:p@h/db\n"
            "DEEPSEEK_API_KEY=fake-old-key-cccccccccccc\n"
        )
        self.env_file.chmod(0o600)
        self.providers = root / "providers.toml"
        base = f"http://127.0.0.1:{self.port}"
        self.providers.write_text(
            f'[providers.deepseek]\nbase_url = "{base}"\n'
            'model = "deepseek-flash"  # comment\n\n'
            f'[providers.gemini]\nbase_url = "{base}/v1beta/openai/"\n'
            'model = "gemini-2.5-flash"\n\n'
            '[providers.local]\nbase_url = "http://localhost:11434/v1"\nmodel = "qwen"\n'
            'api_key_env = "LOCAL_AI_API_KEY"\n\n'
            '[capabilities]\n"text.parse" = ["deepseek", "gemini"]\n'
        )
        self.log = root / "bot.log"
        self.log.write_text("old line\n")
        self._stub(
            "sv",
            f'case "$1" in status) cat {root}/sv_status ;; '
            f"restart) echo restart >> {root}/sv_calls; "
            f"cat {root}/startup_log >> {self.log} ;; esac\n",
        )
        (root / "sv_status").write_text("run: bot: (pid 1) 50s\n")
        if shutil.which("timeout") is None:
            self._stub("timeout", 'shift; exec "$@"\n')
        # The script sleeps between health polls; skip the wait in tests.
        self._stub("sleep", "exit 0\n")

    def _stub(self, name: str, body: str) -> None:
        path = self.bin / name
        path.write_text("#!/bin/sh\n" + body)
        path.chmod(0o755)

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        phone = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args: object) -> None:
                pass

            def do_GET(self) -> None:
                if self.path == "/healthz":
                    self.send_response(200 if phone.health_ok else 503)
                    self.end_headers()
                    return
                auth = self.headers.get("Authorization", "")
                phone.auth_seen.append(auth)
                phone.paths.append(self.path)
                if self.path.endswith("/models") and auth == f"Bearer {GOOD}":
                    body = json.dumps({"data": [{"id": m} for m in phone.models]})
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(body.encode())
                elif "/v1beta/" in self.path:  # Gemini: a bad key is a 400, not a 401
                    self.send_response(400)
                    self.end_headers()
                    self.wfile.write(
                        b'{"error": {"status": "INVALID_ARGUMENT", "reason": "API_KEY_INVALID"}}'
                    )
                else:
                    self.send_response(401)
                    self.end_headers()

        return Handler

    def run(self, *args: str, key: str | None = None) -> subprocess.CompletedProcess[str]:
        (self.root / "startup_log").write_text(self.startup_log)
        env = {
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "HOME": str(self.root / "home"),
            "HB_BOT_ENV": str(self.env_file),
            "HB_PROVIDERS_FILE": str(self.providers),
            "HB_STATE_DIR": str(self.root / "state"),
            "HB_BOT_LOG": str(self.log),
            "HEALTH_URL": f"http://127.0.0.1:{self.port}/healthz",
        }
        return subprocess.run(
            ["sh", str(SCRIPT), *args],
            input=key if key is not None else "",
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    def saved(self) -> dict[str, str]:
        lines = self.env_file.read_text().splitlines()
        return dict(line.split("=", 1) for line in lines if "=" in line)

    def restarts(self) -> int:
        calls = self.root / "sv_calls"
        return len(calls.read_text().splitlines()) if calls.exists() else 0

    def close(self) -> None:
        self._server.shutdown()


@pytest.fixture
def phone(tmp_path: Path) -> Iterator[Phone]:
    mock = Phone(tmp_path)
    yield mock
    mock.close()


def test_listing_shows_which_providers_have_a_key_without_revealing_it(phone: Phone) -> None:
    result = phone.run()

    assert result.returncode == 0, result.stderr
    assert "DEEPSEEK_API_KEY" in result.stdout and "ends in …cccc" in result.stdout
    assert "GEMINI_API_KEY" in result.stdout and "not set" in result.stdout
    assert "LOCAL_AI_API_KEY" in result.stdout  # api_key_env from the TOML is honoured
    assert "fake-old-key-cccccccccccc" not in result.stdout


def test_a_good_key_replaces_the_old_one_keeps_the_rest_and_restarts(phone: Phone) -> None:
    result = phone.run("deepseek", key=GOOD + "\n")

    assert result.returncode == 0, result.stderr
    saved = phone.saved()
    assert saved["DEEPSEEK_API_KEY"] == GOOD
    assert saved["TELEGRAM_BOT_TOKEN"] == "123:abc"
    assert saved["DATABASE_URL"] == "postgresql+psycopg://u:p@h/db"
    assert list(saved).count("DEEPSEEK_API_KEY") == 1
    assert stat.S_IMODE(phone.env_file.stat().st_mode) == 0o600
    assert phone.auth_seen == [f"Bearer {GOOD}"]
    assert phone.restarts() == 1
    assert (phone.root / "state" / "expect-restart").exists()  # the watchdog will not cry crash
    assert "AI is on" in result.stderr
    assert GOOD not in result.stdout + result.stderr


def test_a_rejected_key_is_never_saved_and_the_bot_is_not_touched(phone: Phone) -> None:
    before = phone.env_file.read_text()
    result = phone.run("deepseek", key="fake-wrong-key-dddddddddd")

    assert result.returncode == 1
    assert "rejected the key (HTTP 401)" in result.stderr
    assert phone.env_file.read_text() == before
    assert phone.restarts() == 0


def test_a_gemini_style_400_for_a_bad_key_counts_as_rejected(phone: Phone) -> None:
    before = phone.env_file.read_text()
    result = phone.run("gemini", key="fake-gemini-key-eeeeeeeeee")

    assert result.returncode == 1
    assert "invalid API key" in result.stderr and "--no-verify" not in result.stderr
    assert phone.env_file.read_text() == before


def test_a_new_provider_key_is_added(phone: Phone) -> None:
    result = phone.run("gemini", key=GOOD)

    assert result.returncode == 0, result.stderr
    assert phone.saved()["GEMINI_API_KEY"] == GOOD
    assert phone.saved()["DEEPSEEK_API_KEY"] == "fake-old-key-cccccccccccc"


def test_a_model_the_provider_does_not_list_is_a_warning_not_a_failure(phone: Phone) -> None:
    phone.models = ["something-else"]
    result = phone.run("deepseek", key=GOOD)

    assert result.returncode == 0, result.stderr
    assert 'does not include "deepseek-flash"' in result.stderr
    assert phone.saved()["DEEPSEEK_API_KEY"] == GOOD


def test_removing_a_key(phone: Phone) -> None:
    phone.startup_log = "no AI provider configured — receipts and text will need manual entry\n"
    result = phone.run("deepseek", "--remove")

    assert result.returncode == 0, result.stderr
    assert "DEEPSEEK_API_KEY" not in phone.saved()
    assert phone.restarts() == 1
    assert "AI is now off" in result.stderr

    again = phone.run("deepseek", "--remove")
    assert again.returncode == 0 and "no deepseek key to remove" in again.stderr
    assert phone.restarts() == 1


def test_bad_input_is_refused_before_anything_happens(phone: Phone) -> None:
    before = phone.env_file.read_text()

    assert phone.run("nosuchprovider", key=GOOD).returncode == 2
    assert phone.run("deepseek", key="").returncode == 2
    assert phone.run("deepseek", key="short").returncode == 1
    # A value that could break out of the .env line when the file is sourced by a shell.
    injection = phone.run("deepseek", key="fake-key-ffffffffffff;rm-rf")
    assert injection.returncode == 1 and "unexpected characters" in injection.stderr

    assert phone.env_file.read_text() == before
    assert phone.auth_seen == []
    assert phone.restarts() == 0


def test_the_same_key_twice_changes_nothing(phone: Phone) -> None:
    phone.run("deepseek", key=GOOD)
    result = phone.run("deepseek", key=GOOD)

    assert "already the saved deepseek key" in result.stderr
    assert phone.restarts() == 1


def test_no_restart_and_a_stopped_bot_are_left_alone(phone: Phone) -> None:
    assert phone.run("deepseek", "--no-restart", key=GOOD).returncode == 0
    assert phone.restarts() == 0

    (phone.root / "sv_status").write_text("down: bot: 5s\n")
    result = phone.run("gemini", "--no-verify", key=OTHER)
    assert result.returncode == 0, result.stderr
    assert phone.restarts() == 0 and "sv up bot" in result.stderr
    assert phone.saved()["GEMINI_API_KEY"] == OTHER


def test_a_local_provider_is_saved_without_a_network_check(phone: Phone) -> None:
    result = phone.run("local", "--no-restart", key=OTHER)

    assert result.returncode == 0, result.stderr
    assert "Skipping the check" in result.stderr
    assert phone.saved()["LOCAL_AI_API_KEY"] == OTHER


def test_it_reports_when_the_bot_still_says_ai_is_disabled(phone: Phone) -> None:
    phone.startup_log = "AI disabled: provider registry not found\n"
    result = phone.run("deepseek", key=GOOD)

    assert result.returncode == 1
    assert "still disabled" in result.stderr


def test_the_key_never_goes_on_a_command_line() -> None:
    script = SCRIPT.read_text()
    for line in script.splitlines():
        code = line.split("#", 1)[0]
        if "curl" in code:
            assert "$KEY" not in code, line
    assert 'header = "Authorization: Bearer %s"' in script and "-K -" in script


# --- third-party gateways: custom base URL and model --------------------------------------------


def _custom(phone: Phone) -> str:
    return f"http://127.0.0.1:{phone.port}/custom/v1"


def test_a_custom_base_url_and_model_are_saved_and_checked_against_that_address(
    phone: Phone,
) -> None:
    phone.models = ["their-model-name"]
    result = phone.run(
        "deepseek", "--base-url", _custom(phone) + "/", "--model", "their-model-name", key=GOOD
    )

    assert result.returncode == 0, result.stderr
    saved = phone.saved()
    assert saved["DEEPSEEK_API_KEY"] == GOOD
    assert saved["AI_BASE_URL_OVERRIDES"] == f'\'{{"deepseek":"{_custom(phone)}"}}\''
    assert saved["AI_MODEL_OVERRIDES"] == '\'{"deepseek":"their-model-name"}\''
    assert phone.paths == ["/custom/v1/models"]
    assert f"Checking the key at {_custom(phone)} (model their-model-name)" in result.stderr
    assert "Key accepted." in result.stderr and phone.restarts() == 1


def test_a_saved_override_is_used_by_the_next_check(phone: Phone) -> None:
    phone.env_file.write_text(
        phone.env_file.read_text()
        + f'AI_BASE_URL_OVERRIDES=\'{{"deepseek":"{_custom(phone)}"}}\'\n'
        + 'AI_MODEL_OVERRIDES=\'{"deepseek":"their-model-name"}\'\n'
    )
    result = phone.run("deepseek", key=GOOD)

    assert result.returncode == 0, result.stderr
    assert phone.paths == ["/custom/v1/models"]
    assert "their-model-name" in result.stderr


def test_overrides_for_other_providers_are_kept_and_removal_cleans_up(phone: Phone) -> None:
    phone.env_file.write_text(
        phone.env_file.read_text()
        + 'AI_BASE_URL_OVERRIDES=\'{"gemini":"https://gemini.example/v1"}\'\n'
        + 'AI_MODEL_OVERRIDES=\'{"gemini":"gemini-x"}\'\n'
    )
    phone.models = ["their-model-name"]
    assert (
        phone.run(
            "deepseek", "--base-url", _custom(phone), "--model", "their-model-name", key=GOOD
        ).returncode
        == 0
    )
    saved = phone.saved()
    assert "gemini.example" in saved["AI_BASE_URL_OVERRIDES"]
    assert "their-model-name" in saved["AI_MODEL_OVERRIDES"]

    removal = phone.run("deepseek", "--remove")
    assert removal.returncode == 0, removal.stderr
    saved = phone.saved()
    assert "DEEPSEEK_API_KEY" not in saved
    assert saved["AI_BASE_URL_OVERRIDES"] == '\'{"gemini":"https://gemini.example/v1"}\''
    assert saved["AI_MODEL_OVERRIDES"] == '\'{"gemini":"gemini-x"}\''


def test_bad_base_url_or_model_are_refused_before_any_request(phone: Phone) -> None:
    before = phone.env_file.read_text()
    for args in (
        ("--base-url", "ftp://example.com/v1"),
        ("--base-url", "https://example.com/v1 with space"),
        ("--base-url", "https://example.com/v1'"),
        ("--model", "bad model"),
        ("--model", "bad;model"),
    ):
        result = phone.run("deepseek", *args, key=GOOD)
        assert result.returncode == 2, (args, result.stderr)

    assert phone.paths == [] and phone.env_file.read_text() == before
    assert phone.run("deepseek", "--base-url").returncode == 2  # needs a value


def test_listing_shows_the_custom_address_and_model(phone: Phone) -> None:
    phone.run(
        "deepseek",
        "--base-url",
        _custom(phone),
        "--model",
        "their-model-name",
        "--no-verify",
        key=GOOD,
    )

    shown = phone.run().stdout
    assert "model their-model-name" in shown
    assert f"(custom base: {_custom(phone)})" in shown
