#!/data/data/com.termux/files/usr/bin/sh
# Update the Termux packages without breaking the running bot. Installed as ~/bin/hb-update-termux.
#
#   hb-update-termux             backup, stop, upgrade, start, check
#   hb-update-termux --no-backup skip the backup first (faster; not recommended)
#
# Why a routine and not just `pkg upgrade`: upgrading packages under a running server leaves the
# running process on the OLD libraries and binaries. That is how sshd once failed with
# `library "libcrypto.so.4" not found` after an install without an upgrade, and why a
# half-upgraded postgres is not something to leave running. So:
#
#   1. maintenance mode on (alerts paused)           5. `pkg update && pkg upgrade`
#   2. fresh backup (stops if it fails)               6. start postgres, wait until it accepts
#   3. stop the bot, then postgres                   7. start the bot, wait until healthy
#   4. (sshd is left running so you keep access)      8. report the result, alerts back on
#
# If the upgrade fails part-way, the services are still started again and the bot's health tells
# you what state things are in. The last 200 lines of output are kept in ~/logs/termux-update.log.
#
# Exit codes: 0 upgraded and healthy, 1 something failed (see the message and the log).

set -u

NO_BACKUP=false
[ "${1:-}" = "--no-backup" ] && NO_BACKUP=true

PREFIX="${PREFIX:-/data/data/com.termux/files/usr}"
HOME_DIR="${HOME:-/data/data/com.termux/files/home}"
STATE_DIR="${HB_STATE_DIR:-$HOME_DIR/.cache/home-buddy}"
BIN_DIR="${HB_BIN_DIR:-$HOME_DIR/bin}"
LOG_FILE="${HB_UPDATE_LOG:-$HOME_DIR/logs/termux-update.log}"
HEALTH_URL="${HEALTH_URL:-http://127.0.0.1:8080/healthz}"
NOTIFY="${HB_NOTIFY:-$BIN_DIR/hb-notify}"
export SVDIR="${SVDIR:-$PREFIX/var/service}"

mkdir -p "$STATE_DIR" "$(dirname "$LOG_FILE")"
# Show everything on the terminal and keep the last 200 lines.
exec 3>&1
exec >> "$LOG_FILE" 2>&1
# log goes to the log file (stdout is redirected there); say goes to your terminal (fd 3).
log() { printf '%s %s\n' "$(date +%Y-%m-%dT%H:%M:%S)" "$*"; }
say() { printf '%s\n' "$*" >&3; }
fail() {
    say "FAILED: $*"
    log "FAILED: $*"
    tail -n 200 "$LOG_FILE" > "$LOG_FILE.tmp" && mv "$LOG_FILE.tmp" "$LOG_FILE"
    if [ -x "$NOTIFY" ]; then
        "$NOTIFY" "🔴 Termux update problem: $*. The bot may be down. See: ~/logs/termux-update.log" || true
    fi
    exit 1
}

wait_ready() { # wait_ready <seconds>: postgres accepting connections
    waited=0
    while [ "$waited" -lt "$1" ]; do
        pg_isready -q -h 127.0.0.1 -p 5432 && return 0
        sleep 2; waited=$((waited + 2))
    done
    return 1
}
wait_healthy() { # wait_healthy <seconds>: bot /healthz says ok
    waited=0
    while [ "$waited" -lt "$1" ]; do
        body="$(curl -fsS -m 5 "$HEALTH_URL" 2>/dev/null || true)"
        # The real /healthz payload has spaces: {"status": "ok", ...}. Match it tolerantly.
        if [ -n "$body" ] && printf '%s' "$body" | grep -Eq '"status"[[:space:]]*:[[:space:]]*"ok"'; then return 0; fi
        sleep 3; waited=$((waited + 3))
    done
    return 1
}

created_maintenance=false
finish() {
    [ "$created_maintenance" = true ] && rm -f "$STATE_DIR/maintenance"
}
trap finish EXIT

say "== 1/6 alerts paused (maintenance mode)"
log "update started; no-backup=$NO_BACKUP"
if [ ! -f "$STATE_DIR/maintenance" ]; then
    touch "$STATE_DIR/maintenance"
    created_maintenance=true
fi

if [ "$NO_BACKUP" = false ]; then
    say "== 2/6 backup first"
    if [ -x "$BIN_DIR/hb-backup" ]; then
        "$BIN_DIR/hb-backup" || fail "the backup failed, so the upgrade was not started"
    else
        log "hb-backup not found, skipped"
    fi
else
    say "== 2/6 backup skipped (--no-backup)"
fi

say "== 3/6 stopping the bot and the database"
sv down bot >/dev/null 2>&1 || true
sleep 3
sv down postgres >/dev/null 2>&1 || true
waited=0
while pg_isready -q -h 127.0.0.1 -p 5432 && [ "$waited" -lt 30 ]; do sleep 1; waited=$((waited + 1)); done
log "services down; postgres stopped after ${waited}s"

say "== 4/6 updating packages (this can take a few minutes)"
upgrade_ok=true
pkg update -y || upgrade_ok=false
if [ "$upgrade_ok" = true ]; then
    pkg upgrade -y -o Dpkg::Options::=--force-confnew || upgrade_ok=false
fi

say "== 5/6 starting the database"
sv up postgres >/dev/null 2>&1 || true
if ! wait_ready 60; then
    [ "$upgrade_ok" = true ] || fail "package upgrade failed AND postgres did not come back; ssh in and check: sv status postgres"
    fail "postgres did not come back within 60 s after the upgrade"
fi

say "== 6/6 starting the bot"
sv up bot >/dev/null 2>&1 || true
if ! wait_healthy 90; then
    [ "$upgrade_ok" = true ] || fail "package upgrade failed and the bot did not come back healthy; ssh in and check: tail ~/logs/bot/current"
    fail "the bot did not come back healthy within 90 s. Read: tail ~/logs/bot/current"
fi
[ "$upgrade_ok" = true ] || fail "packages were only partly upgraded, but the bot is healthy again. See: ~/logs/termux-update.log"

sv status bot | cut -c1-40 >&3
say "Termux packages updated. The bot is healthy."
log "update ok"
if [ -x "$NOTIFY" ]; then
    "$NOTIFY" --silent "✅ Termux packages updated. The bot was restarted and is healthy." || true
fi
exit 0
