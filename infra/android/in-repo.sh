#!/bin/bash
# Runs INSIDE proot Debian. Enters the checkout, loads the bot's .env into the environment, and
# execs whatever follows:
#
#   proot-distro login debian -- /opt/home-buddy/infra/android/in-repo.sh .venv/bin/finance-bot
#   proot-distro login debian -- /opt/home-buddy/infra/android/in-repo.sh \
#       .venv/bin/alembic -c packages/hb-db/alembic.ini upgrade head
#
# Why the explicit load: pydantic-settings reads .env for `Settings`, but the AI provider keys
# (DEEPSEEK_API_KEY, ...) and DATABASE_URL for alembic come straight from os.environ. Docker's
# env_file does that export on the VPS; this script is its equivalent. Values containing spaces
# or JSON must be single-quoted in .env.

set -euo pipefail

REPO="${HB_REPO:-/opt/home-buddy}"
cd "$REPO"

export TZ="${TZ:-Asia/Jakarta}"
export PATH="$HOME/.local/bin:$PATH"

if [ ! -f .env ]; then
    echo "in-repo.sh: $REPO/.env is missing" >&2
    exit 1
fi

set -a
# shellcheck disable=SC1091
. ./.env
set +a

# Settings() looks for ./.env itself, and the repo root is where we are.
exec "$@"
