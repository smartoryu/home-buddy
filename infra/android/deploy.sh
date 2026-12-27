#!/data/data/com.termux/files/usr/bin/sh
# Deploy a tag (or sha, or origin/<branch>) to the phone. Installed as ~/bin/home-buddy-deploy;
# run it from the Mac:
#
#   ssh hb-phone home-buddy-deploy v0.4.0
#
# Same sequence as the VPS deploy (.github/workflows/deploy.yml), minus the image:
#   backup → checkout → uv sync → migrate → restart → health check → (roll back on failure)
#
# The old bot keeps running while dependencies install and the migration runs; it is only
# restarted after the migration succeeded. A rollback restores the previous CODE. It cannot
# undo a migration that already ran — if that is the problem, restore the database from the
# backup taken in step 1 (docs/deploy-vps.md, "Restore").
#
# Do not deploy a ref older than the commit that added infra/android/: the scripts this relies on
# would not exist there. The script checks and rolls back if they are missing.

set -u

TARGET="${1:?usage: home-buddy-deploy <tag|sha|origin/branch>}"

PREFIX="${PREFIX:-/data/data/com.termux/files/usr}"
HOME_DIR="${HOME:-/data/data/com.termux/files/home}"
ENV_FILE="${HB_ENV_FILE:-$HOME_DIR/.config/home-buddy/android.env}"
BIN_DIR="${HB_BIN_DIR:-$HOME_DIR/bin}"
export SVDIR="${SVDIR:-$PREFIX/var/service}"

if [ -f "$ENV_FILE" ]; then
    set -a
    # shellcheck disable=SC1090
    . "$ENV_FILE"
    set +a
fi
HEALTH_URL="${HEALTH_URL:-http://127.0.0.1:8080/healthz}"

STATE_DIR="${HB_STATE_DIR:-$HOME_DIR/.cache/home-buddy}"
# Tell the watchdog the next uptime reset is a planned restart, not a crash.
mark_restart() { mkdir -p "$STATE_DIR" && touch "$STATE_DIR/expect-restart"; }

log() { printf '\n\033[1m== %s\033[0m\n' "$*"; }

# in_debian '<shell snippet>': runs in the checkout, inside proot, with uv on PATH.
in_debian() {
    proot-distro login debian --shared-tmp -- \
        bash -c 'export PATH="$HOME/.local/bin:$PATH"; cd /opt/home-buddy && '"$1"
}

in_repo() { in_debian "infra/android/in-repo.sh $1"; }

wait_healthy() { # wait_healthy <seconds>
    waited=0
    while [ "$waited" -lt "$1" ]; do
        if curl -fsS -m 5 -o /dev/null "$HEALTH_URL"; then return 0; fi
        sleep 3
        waited=$((waited + 3))
    done
    return 1
}

PREV="$(in_debian 'git rev-parse HEAD' | tr -d '\r\n')"
if [ -z "$PREV" ]; then
    echo "cannot read the current commit — is /opt/home-buddy a git checkout?" >&2
    exit 1
fi

rollback() {
    log "FAILED — rolling back the code to $PREV"
    in_debian "git checkout --detach '$PREV' && uv sync --frozen --no-dev --all-packages"
    mark_restart
    sv restart bot
    if wait_healthy 90; then
        echo "rolled back; the bot is healthy on the previous code."
        echo "NOTE: a migration that already ran was NOT reverted. If it is the cause, restore the backup."
    else
        echo "rolled back but the bot is still unhealthy — check ~/logs/bot/current" >&2
    fi
    exit 1
}

log "1/5 backup"
if ! "$BIN_DIR/hb-backup"; then
    echo "backup failed — not deploying" >&2
    exit 1
fi

log "2/5 checkout $TARGET and install dependencies"
in_debian "git fetch --tags --prune origin && git checkout --detach '$TARGET' \
    && uv sync --frozen --no-dev --all-packages" || rollback
in_debian 'test -x infra/android/in-repo.sh' || {
    echo "$TARGET has no infra/android/in-repo.sh (older than the Android support)" >&2
    rollback
}

log "3/5 migrate"
in_repo '.venv/bin/alembic -c packages/hb-db/alembic.ini upgrade head' || rollback

log "4/5 restart"
mark_restart
sv restart bot || rollback

log "5/5 health"
wait_healthy 90 || rollback
in_repo ".venv/bin/python scripts/healthcheck.py --http $HEALTH_URL --db" || rollback

echo
echo "deploy ok: $(in_debian 'git describe --tags --always' | tr -d '\r\n')"
