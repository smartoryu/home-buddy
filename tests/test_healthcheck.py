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


def test_database_check_reads_alembics_real_column(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """Alembic stores the revision in `alembic_version.version_num`, not `version`.

    A stub connection records the SQL: querying the wrong column fails on a real database but
    passes any test that never talks to one, so assert on the statement itself.
    """
    import psycopg

    executed: list[str] = []

    class _Cursor:
        def __enter__(self):  # type: ignore[no-untyped-def]
            return self

        def __exit__(self, *_exc):  # type: ignore[no-untyped-def]
            return False

        def execute(self, sql: str) -> None:
            executed.append(sql)

        def fetchone(self):  # type: ignore[no-untyped-def]
            return (14,) if "information_schema" in executed[-1] else ("0002",)

    class _Connection:
        def __enter__(self):  # type: ignore[no-untyped-def]
            return self

        def __exit__(self, *_exc):  # type: ignore[no-untyped-def]
            return False

        def cursor(self) -> _Cursor:
            return _Cursor()

    monkeypatch.setattr(psycopg, "connect", lambda *_a, **_k: _Connection())

    ok, detail = healthcheck.check_database("postgresql+psycopg://u:p@h/db")

    assert ok, detail
    assert "alembic 0002" in detail
    assert any("version_num" in sql for sql in executed)
