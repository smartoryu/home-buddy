"""Health-check script: a pass, a fail, and a missing database."""

from __future__ import annotations

import importlib.util
from pathlib import Path

SPEC = importlib.util.spec_from_file_location(
    "healthcheck", Path(__file__).resolve().parents[1] / "scripts" / "healthcheck.py"
)
assert SPEC and SPEC.loader
healthcheck = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(healthcheck)


def test_http_failure_is_reported(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    def boom(*_args, **_kwargs):  # type: ignore[no-untyped-def]
        raise TimeoutError("slow")

    monkeypatch.setattr(healthcheck.urllib.request, "urlopen", boom)
    ok, detail = healthcheck.check_http("http://127.0.0.1:9/healthz")
    assert not ok
    assert "unreachable" in detail


def test_database_without_url(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.delenv("DATABASE_URL", raising=False)
    ok, detail = healthcheck.check_database(None)
    assert not ok
    assert "DATABASE_URL" in detail


def test_main_with_nothing_requested_falls_back_to_http(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    called: list[str] = []

    def fake(url: str, **kwargs):  # type: ignore[no-untyped-def]
        called.append(url)
        return True, "200 ok"

    monkeypatch.setattr(healthcheck, "check_http", fake)
    monkeypatch.setenv("HEALTH_URL", "http://example.test/healthz")

    assert healthcheck.main([]) == 0
    assert called == ["http://example.test/healthz"]


def test_main_returns_nonzero_when_a_check_fails(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(healthcheck, "check_database", lambda *_a, **_k: (False, "nope"))
    assert healthcheck.main(["--db"]) == 1
