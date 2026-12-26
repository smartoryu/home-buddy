#!/data/data/com.termux/files/usr/bin/sh
# Every 2 minutes from cron (installed as ~/bin/hb-watchdog).
#
#   healthy   → reset the failure counter, ping Healthchecks.io
#   unhealthy → count; at FAIL_THRESHOLD in a row, `sv restart bot` and flag a failure
#   battery   → too hot, or off the charger → flag a failure instead of a success ping
#
# The success ping is the dead-man switch: if the phone, Wi-Fi, Termux or this script stops,
# the pings stop and Healthchecks.io alerts you on Telegram. A monitor living on the phone cannot
# report that the phone is dead, which is why Gatus is not used here.
#
# Silent when everything is fine; logs only on trouble (cron appends it to ~/logs/watchdog.log).

set -u

PREFIX="${PREFIX:-/data/data/com.termux/files/usr}"
HOME_DIR="${HOME:-/data/data/com.termux/files/home}"
ENV_FILE="${HB_ENV_FILE:-$HOME_DIR/.config/home-buddy/android.env}"
STATE_DIR="${HB_STATE_DIR:-$HOME_DIR/.cache/home-buddy}"

if [ -f "$ENV_FILE" ]; then
    set -a
    # shellcheck disable=SC1090
    . "$ENV_FILE"
    set +a
fi

HEALTH_URL="${HEALTH_URL:-http://127.0.0.1:8080/healthz}"
FAIL_THRESHOLD="${FAIL_THRESHOLD:-3}"
MAX_TEMP_C="${MAX_TEMP_C:-45}"
# cron has no SVDIR; without it `sv` cannot find the services.
export SVDIR="${SVDIR:-$PREFIX/var/service}"

mkdir -p "$STATE_DIR"
FAILS_FILE="$STATE_DIR/health-fails"

log() { printf '%s %s\n' "$(date +%Y-%m-%dT%H:%M:%S)" "$*"; }

# ping_hc <suffix> <message>: suffix is "" for success or "/fail".
ping_hc() {
    [ -n "${HC_PING_URL:-}" ] || return 0
    curl -fsS -m 10 --retry 2 -o /dev/null --data-raw "${2:-}" "${HC_PING_URL}${1:-}" \
        || log "WARN: Healthchecks.io ping failed"
}

battery_problem=""
if command -v termux-battery-status >/dev/null 2>&1 && command -v jq >/dev/null 2>&1; then
    battery="$(timeout 15 termux-battery-status 2>/dev/null || true)"
    if [ -n "$battery" ]; then
        temp="$(printf '%s' "$battery" | jq -r '.temperature // empty')"
        plugged="$(printf '%s' "$battery" | jq -r '.plugged // empty')"
        level="$(printf '%s' "$battery" | jq -r '.percentage // empty')"
        if [ -n "$temp" ] && awk -v t="$temp" -v m="$MAX_TEMP_C" 'BEGIN { exit !(t > m) }'; then
            battery_problem="battery hot: ${temp}C (limit ${MAX_TEMP_C}C)"
        elif [ "$plugged" = "UNPLUGGED" ]; then
            battery_problem="phone is off the charger (battery ${level}%)"
        fi
    fi
fi

if body="$(curl -fsS -m 5 "$HEALTH_URL" 2>&1)"; then
    echo 0 > "$FAILS_FILE"
    if [ -n "$battery_problem" ]; then
        log "WARN: $battery_problem"
        ping_hc /fail "$battery_problem"
    else
        ping_hc "" "ok"
    fi
    exit 0
fi

fails="$(cat "$FAILS_FILE" 2>/dev/null || echo 0)"
fails=$((fails + 1))
echo "$fails" > "$FAILS_FILE"
log "health check failed ($fails/$FAIL_THRESHOLD): $body"

if [ "$fails" -ge "$FAIL_THRESHOLD" ]; then
    echo 0 > "$FAILS_FILE"
    # `sv restart` also STARTS a service that was stopped on purpose (a `down` file, or
    # `sv down bot` during a cutover) — and a second poller on the same token gets 409s from
    # Telegram. Only touch a bot that runit believes should be running.
    if sv status bot 2>/dev/null | grep -q '^run:'; then
        log "restarting bot"
        sv restart bot || log "ERROR: sv restart bot failed"
        ping_hc /fail "bot unhealthy for $FAIL_THRESHOLD checks, restarted"
    else
        log "bot is stopped on purpose (sv status: $(sv status bot 2>&1)) — not restarting"
        ping_hc /fail "bot is down"
    fi
fi
exit 1
