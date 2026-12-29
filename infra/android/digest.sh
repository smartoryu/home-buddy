#!/data/data/com.termux/files/usr/bin/sh
# Daily summary message at 08:00 (cron; installed as ~/bin/hb-digest).
#
# Doubles as the free "is the phone alive?" signal: the watchdog's alerts all come FROM the phone,
# so if the phone dies or loses the internet it cannot tell you. This message arriving every
# morning is the proof it did not. No message by about 08:30 means go and look at the phone.
#
#   hb-digest            send it
#   hb-digest --print    show it here instead of sending (for testing)
#
# It also trims the cron logs (watchdog.log, digest.log, backup.log) once they pass LOG_MAX_KB
# (default 1024): the newest half is kept. The watchdog writes every 2 minutes, so without this
# they would grow without limit on a phone that runs for years.

set -u

MODE="${1:-}"
PREFIX="${PREFIX:-/data/data/com.termux/files/usr}"
HOME_DIR="${HOME:-/data/data/com.termux/files/home}"
ENV_FILE="${HB_ENV_FILE:-$HOME_DIR/.config/home-buddy/android.env}"
STATE_DIR="${HB_STATE_DIR:-$HOME_DIR/.cache/home-buddy}"
BIN_DIR="${HB_BIN_DIR:-$HOME_DIR/bin}"
NOTIFY="${HB_NOTIFY:-$BIN_DIR/hb-notify}"

if [ -f "$ENV_FILE" ]; then
    set -a
    # shellcheck disable=SC1090
    . "$ENV_FILE"
    set +a
fi
HEALTH_URL="${HEALTH_URL:-http://127.0.0.1:8080/healthz}"
LOG_DIR="${HB_LOG_DIR:-$HOME_DIR/logs}"
LOG_MAX_KB="${LOG_MAX_KB:-1024}"

fmt_dur() { # fmt_dur <seconds>
    d=$(($1 / 86400))
    h=$(($1 % 86400 / 3600))
    m=$(($1 % 3600 / 60))
    if [ "$d" -gt 0 ]; then
        printf '%sd %sh' "$d" "$h"
    elif [ "$h" -gt 0 ]; then
        printf '%sh %sm' "$h" "$m"
    else
        printf '%sm' "$m"
    fi
}

q() { # q <sql>: one result per line, columns split by |
    psql -X -h "${PGHOST:-127.0.0.1}" -p "${PGPORT:-5432}" -U "${PGUSER:-homebuddy}" \
        -d "${PGDATABASE:-homebuddy}" -tA -F '|' -c "$1" 2>/dev/null
}

# money <rows of "currency|count|sum_minor">: "3 transactions, Rp 120.000" per currency.
# IDR has no minor unit (1 minor = 1 rupiah, see hb_core.money); everything else is cents.
money() {
    awk -F'|' '
        function commas(n,   s, out) {
            s = sprintf("%d", n); out = ""
            while (length(s) > 3) { out = "." substr(s, length(s) - 2) out; s = substr(s, 1, length(s) - 3) }
            return s out
        }
        NF >= 3 {
            amount = ($1 == "IDR") ? "Rp " commas($3) : $1 " " sprintf("%.2f", $3 / 100)
            printf "%s%d tx, %s", (n++ ? "; " : ""), $2, amount
        }
        END { if (!n) printf "none" }'
}

lines=""
add() { lines="$lines
$1"; }

# --- bot ---------------------------------------------------------------------------------------
if body="$(curl -fsS -m 5 "$HEALTH_URL" 2>&1)"; then
    up="$(printf '%s' "$body" | jq -r '.uptime_seconds // 0 | floor' 2>/dev/null || echo 0)"
    ver="$(printf '%s' "$body" | jq -r '.version // "?"' 2>/dev/null)"
    add "🤖 Bot: healthy, up $(fmt_dur "${up:-0}") (v$ver)"
else
    add "⚠️ Bot: NOT HEALTHY ($(printf '%s' "$body" | head -n 1 | cut -c1-100))"
fi

# --- the last 24 hours -------------------------------------------------------------------------
since=$(($(date +%s) - 86400))
counts="$(awk -v s="$since" '$1 >= s { c[$2]++ } END { printf "%d %d %d", c["watchdog-restart"], c["bot-restart"], c["reboot"] }' \
    "$STATE_DIR/events.log" 2>/dev/null || echo "0 0 0")"
restarts=${counts%% *}
rest="${counts#* }"
crashes=${rest%% *}
reboots=${rest#* }
add "🔁 Last 24 h: $restarts automatic restart(s) by the watchdog, $crashes crash(es), $reboots phone reboot(s)"

# --- money -------------------------------------------------------------------------------------
if q "select 1" >/dev/null; then
    recent="$(q "select currency, count(*), coalesce(sum(amount_minor), 0) from transactions where status = 'confirmed' and created_at >= now() - interval '24 hours' group by currency order by currency" | money)"
    month="$(q "select currency, count(*), coalesce(sum(amount_minor), 0) from transactions where status = 'confirmed' and occurred_at >= date_trunc('month', now()) group by currency order by currency" | money)"
    size="$(q "select pg_size_pretty(pg_database_size(current_database()))")"
    add "🧾 Recorded in the last 24 h: $recent"
    add "📅 This month so far: $month"
    add "🗄 Database: ${size:-?}"
else
    add "⚠️ Database: cannot connect"
fi

# --- the phone ---------------------------------------------------------------------------------
if command -v termux-battery-status >/dev/null 2>&1; then
    battery="$(timeout 15 termux-battery-status 2>/dev/null || true)"
    if [ -n "$battery" ]; then
        add "🔋 Battery: $(printf '%s' "$battery" | jq -r '"\(.percentage)%, \(.plugged), \(.temperature)°C"' 2>/dev/null)"
    fi
fi
add "💾 Storage: $(df -Pk "$HOME_DIR" | awk 'NR == 2 { printf "%.1f GB free (%s used)", $4 / 1048576, $5 }'), memory: $(free -m 2>/dev/null | awk '/^Mem:/ { printf "%.1f GB available", $7 / 1024 }')"

if [ -n "${BACKUP_AGE_RECIPIENT:-}${RESTIC_REPOSITORY:-}" ]; then
    where=""
    [ -n "${BACKUP_AGE_RECIPIENT:-}" ] && where="Telegram"
    [ -n "${RESTIC_REPOSITORY:-}" ] && where="${where:+$where + }storage service"
    last_backup="$(cat "$STATE_DIR/last-backup" 2>/dev/null || true)"
    if [ -z "$last_backup" ]; then
        add "📦 Backups ($where): set up, none has run yet (the first is at 02:30)"
    else
        since=$(($(date +%s) - last_backup))
        if [ "$since" -ge $((${BACKUP_MAX_AGE_HOURS:-360} * 3600)) ]; then
            add "⚠️ Backups ($where): last OK $(fmt_dur "$since") ago, OVERDUE"
        else
            add "📦 Backups ($where): last OK $(fmt_dur "$since") ago"
        fi
    fi
else
    add "📦 Backups: NOT configured, so there is no copy of the data off this phone"
fi

# --- open problems -----------------------------------------------------------------------------
open=""
for f in "$STATE_DIR"/alerts/*; do
    [ -f "$f" ] || continue
    open="$open $(basename "$f")"
done
if [ -f "$STATE_DIR/maintenance" ]; then
    add "🛠 Maintenance mode is ON: alerts are silenced"
fi
if [ -n "$open" ]; then
    add "🔴 Open problems:$open"
else
    add "🟢 No open problems"
fi

# Keep the event log from growing forever: only the last 1000 lines matter.
if [ -f "$STATE_DIR/events.log" ] && [ "$(wc -l < "$STATE_DIR/events.log")" -gt 1000 ]; then
    tail -n 500 "$STATE_DIR/events.log" > "$STATE_DIR/events.log.tmp" \
        && mv "$STATE_DIR/events.log.tmp" "$STATE_DIR/events.log"
fi

# Trim the logs the crontab writes. The file is reopened by the next cron line, so replacing it
# with its own newest half loses nothing that matters.
for name in watchdog.log digest.log backup.log; do
    f="$LOG_DIR/$name"
    [ -f "$f" ] || continue
    size_kb=$(($(wc -c < "$f") / 1024))
    if [ "$size_kb" -ge "$LOG_MAX_KB" ]; then
        tail -c $((LOG_MAX_KB * 1024 / 2)) "$f" > "$f.tmp" && mv "$f.tmp" "$f"
    fi
done

message="🏠 Home Buddy, daily summary $(date '+%a %d %b %H:%M')
$lines

(No message like this by 08:30 means the phone is offline: go and check it.)"

if [ "$MODE" = "--print" ]; then
    printf '%s\n' "$message"
    exit 0
fi

if [ ! -x "$NOTIFY" ]; then
    echo "digest: $NOTIFY not found" >&2
    exit 1
fi
"$NOTIFY" --silent "$message"
rc=$?
[ "$rc" -eq 3 ] && rc=0 # nothing configured: nothing to send
exit "$rc"
