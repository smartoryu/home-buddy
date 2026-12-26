#!/usr/bin/env python3
"""Post-deploy (and on-demand) health check.

Three independent checks, each with its own reason to exist:

* ``--http``  the bot's ``/healthz`` — the container is up and the database answers
* ``--db``    the database directly — catches "bot thinks it's fine but migrations did not run"
* ``--capabilities``  each configured AI model's real input modalities from ``GET /models``

Exit code is 0 only when every requested check passes, so CI can gate a deploy on it.

    scripts/healthcheck.py --http http://127.0.0.1:8080/healthz --db
    scripts/healthcheck.py --capabilities
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def check_http(url: str, *, timeout: float = 5.0) -> tuple[bool, str]:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            body = response.read().decode("utf-8", "replace")
            payload = json.loads(body) if body.strip().startswith("{") else {}
            ok = response.status == 200 and payload.get("status") == "ok"
            status = payload.get("status", "?")
            return ok, (
                f"{response.status} {status} db={payload.get('database')} "
                f"telegram={payload.get('telegram')}"
            )
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        return False, f"unreachable: {exc}"
    except urllib.error.HTTPError as exc:  # 503 is a valid, informative answer
        return False, f"{exc.code} {exc.reason}"


def check_database(dsn: str | None = None) -> tuple[bool, str]:
    dsn = dsn or os.environ.get("DATABASE_URL")
    if not dsn:
        return False, "DATABASE_URL is not set"
    try:
        import psycopg

        with (
            psycopg.connect(dsn.replace("+psycopg", ""), connect_timeout=5) as conn,
            conn.cursor() as cur,
        ):
            cur.execute(
                "select count(*) from information_schema.tables where table_schema = 'public'"
            )
            tables = int(cur.fetchone()[0])
            cur.execute("select version_num from alembic_version")
            version = cur.fetchone()
        if tables < 10:
            return False, f"only {tables} tables — migrations did not run"
        return True, f"{tables} tables, alembic {version[0] if version else 'none'}"
    except Exception as exc:  # any failure is a failed check
        return False, f"{type(exc).__name__}: {exc}"


async def probe_capabilities(providers_file: Path) -> tuple[bool, str]:
    """Ask each provider what its model actually accepts; never trust the TOML alone."""
    try:
        from openai import AsyncOpenAI

        from hb_ai.config import load_registry
    except ImportError as exc:  # pragma: no cover - run inside the venv
        return False, f"import failed: {exc}"

    registry = load_registry(providers_file)
    lines: list[str] = []
    all_ok = True
    for name, provider in registry.providers.items():
        if not provider.enabled():
            lines.append(f"{name}: skipped (no {provider.key_env})")
            continue
        client = AsyncOpenAI(
            api_key=provider.api_key() or "not-needed",
            base_url=provider.base_url,
            timeout=10,
            max_retries=0,
        )
        try:
            models = await client.models.list()
            found = {model.id: model for model in models.data}
            entry = found.get(provider.model)
            if entry is None:
                lines.append(f"{name}: {provider.model} not listed by the provider")
                all_ok = False
                continue
            modalities = getattr(entry, "input_modalities", None) or ["text"]
            vision = "image" in modalities
            flag = "ok" if vision == provider.vision else "DRIFT"
            if flag == "DRIFT":
                all_ok = False
            lines.append(
                f"{name}: {provider.model} input={','.join(modalities)} "
                f"declared_vision={provider.vision} → {flag}"
            )
        except Exception as exc:  # report the provider, do not crash the probe
            lines.append(f"{name}: probe failed — {type(exc).__name__}: {exc}")
            all_ok = False
        finally:
            await client.close()
    return all_ok, "\n  ".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Home Buddy health check")
    parser.add_argument(
        "--http", default=os.environ.get("HEALTH_URL", ""), help="health endpoint URL"
    )
    parser.add_argument("--db", action="store_true", help="check the database and migrations")
    parser.add_argument("--capabilities", action="store_true", help="probe AI model modalities")
    parser.add_argument(
        "--providers",
        default=os.environ.get(
            "AI_PROVIDERS_FILE", str(REPO_ROOT / "packages/hb-ai/providers.toml")
        ),
    )
    args = parser.parse_args(argv)

    if not (args.http or args.db or args.capabilities):
        args.http = os.environ.get("HEALTH_URL", "http://127.0.0.1:8080/healthz")

    failures = 0
    if args.http:
        ok, detail = check_http(args.http)
        print(f"{'PASS' if ok else 'FAIL'} http        {args.http} — {detail}")
        failures += 0 if ok else 1

    if args.db:
        ok, detail = check_database()
        print(f"{'PASS' if ok else 'FAIL'} database    — {detail}")
        failures += 0 if ok else 1

    if args.capabilities:
        ok, detail = asyncio.run(probe_capabilities(Path(args.providers)))
        print(f"{'PASS' if ok else 'FAIL'} capabilities\n  {detail}")
        failures += 0 if ok else 1

    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
