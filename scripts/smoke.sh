#!/usr/bin/env bash
# End-to-end smoke test: real Postgres, real migrations, real services.
#
#   scripts/smoke.sh              # uses the local compose stack
#   SMOKE_ADMIN_URL=... scripts/smoke.sh
#
# Safe: it creates and drops its own throwaway database, and never touches the dev one.

set -euo pipefail
cd "$(dirname "$0")/.."

if ! docker compose -f docker/compose.yaml ps --status running --quiet 2>/dev/null | grep -q .; then
    echo "→ starting postgres"
    docker compose -f docker/compose.yaml up -d --wait
fi

echo "→ running the scenario"
uv run python scripts/smoke.py
