#!/data/data/com.termux/files/usr/bin/sh
# Every 2 minutes from cron (installed as ~/bin/hb-watchdog).
#
# What it watches, and what you hear about (through hb-notify, i.e. Telegram / ntfy):
#
#   bot health     3 failed checks in a row → restart it, and tell you. Stopped on purpose
#                  (`sv down bot`) → tell you too, but never start it.
#   bot restarted  the bot's uptime went backwards: it crashed and runit brought it back.
#   battery        hotter than MAX_TEMP_C, or off the charger.
#   storage        less than MIN_FREE_MB free.
#   backups        a destination is configured but the last success is older than BACKUP_MAX_AGE_HOURS.
#   phone reboot   the kernel boot id changed.
#
# Problems are *states*: one message when it starts, a reminder every REMIND_HOURS while it
# lasts, one "resolved" when it ends. A message that could not be delivered is retried on the
# next run. `touch ~/.cache/home-buddy/maintenance` silences everything while you work on it.
#
# Nothing running ON the phone can report that the phone is dead: the 08:00 hb-digest message not
# arriving is the signal for that.
#
# Silent when everything is fine; logs only on trouble (cron appends to ~/logs/watchdog.log).

set -u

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
FAIL_THRESHOLD="${FAIL_THRESHOLD:-3}"
MAX_TEMP_C="${MAX_TEMP_C:-45}"
MIN_FREE_MB="${MIN_FREE_MB:-2048}"
REMIND_HOURS="${REMIND_HOURS:-6}"
#: Scheduled backups are bi-weekly (14 days); alert only after 15 days without success.
BACKUP_MAX_AGE_HOURS="${BACKUP_MAX_AGE_HOURS:-360}"
# cron has no SVDIR; without it `sv` cannot find the services.
export SVDIR="${SVDIR:-$PREFIX/var/service}"

mkdir -p "$STATE_DIR/alerts"
FAILS_FILE="$STATE_DIR/health-fails"

# One run at a time: a slow Telegram call must not stack up behind the next cron tick.
exec 9>"$STATE_DIR/watchdog.lock"
flock -n 9 || exit 0

log() { printf '%s %s\n' "$(date +%Y-%m-%dT%H:%M:%S)" "$*"; }
now() { date +%s; }
event() { printf '%s %s\n' "$(now)" "$1" >> "$STATE_DIR/events.log"; }
maintenance() { [ -f "$STATE_DIR/maintenance" ]; }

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

# notify <text>: 0 = delivered (or nothing is configured), 1 = failed, try again next run.
notify() {
    if maintenance; then
        log "maintenance: not sending: $1"
        return 0
    fi
    if [ ! -x "$NOTIFY" ]; then
        log "WARN: $NOTIFY not found, cannot send: $1"
        return 1
    fi
    "$NOTIFY" "$1"
    case $? in
        0 | 3) return 0 ;; # 3 = no channel configured: nobody to tell
    esac
    log "WARN: notification failed (will retry): $1"
    return 1
}

# alert_raise <key> <text>: a problem exists. Idempotent: tells you once, then reminds.
alert_raise() {
    maintenance && return 0
    f="$STATE_DIR/alerts/$1"
    t="$(now)"
    if [ ! -f "$f" ]; then
        log "ALERT $1: $2"
        if notify "🔴 $2"; then
            printf '%s %s\n' "$t" "$t" > "$f"
            event "$1"
        fi
        return 0
    fi
    since=$t
    last=$t
    read -r since last < "$f" || true
    if [ $((t - last)) -ge $((REMIND_HOURS * 3600)) ]; then
        if notify "🔴 Still: $2 (for $(fmt_dur $((t - since))))"; then
            printf '%s %s\n' "$since" "$t" > "$f"
        fi
    fi
}

# alert_clear <key> <text>: the problem is over. Silent if it was never reported.
alert_clear() {
    f="$STATE_DIR/alerts/$1"
    [ -f "$f" ] || return 0
    maintenance && return 0
    since=$(now)
    read -r since _ < "$f" || true
    if notify "✅ $2 (it lasted $(fmt_dur $(($(now) - since))))"; then
        rm -f "$f"
        log "RESOLVED $1"
    fi
}

# --- phone rebooted? ---------------------------------------------------------------------------
boot_id="$(cat "${HB_BOOT_ID_FILE:-/proc/sys/kernel/random/boot_id}" 2>/dev/null || true)"
if [ -n "$boot_id" ]; then
    prev_boot="$(cat "$STATE_DIR/boot-id" 2>/dev/null || true)"
    if [ -z "$prev_boot" ]; then
        echo "$boot_id" > "$STATE_DIR/boot-id"
    elif [ "$prev_boot" != "$boot_id" ]; then
        log "phone rebooted"
        if notify "📱 The phone restarted, and Termux and the services are back up."; then
            echo "$boot_id" > "$STATE_DIR/boot-id"
            # The bot restarted too, because the phone did. Forget its baseline so the check
            # below does not report the same event a second time as a crash.
            rm -f "$STATE_DIR/bot-start" "$STATE_DIR/expect-restart"
            event reboot
        fi
    fi
fi

# --- battery -----------------------------------------------------------------------------------
if command -v termux-battery-status >/dev/null 2>&1 && command -v jq >/dev/null 2>&1; then
    battery="$(timeout 15 termux-battery-status 2>/dev/null || true)"
    if [ -n "$battery" ]; then
        temp="$(printf '%s' "$battery" | jq -r '.temperature // empty' 2>/dev/null)"
        plugged="$(printf '%s' "$battery" | jq -r '.plugged // empty' 2>/dev/null)"
        level="$(printf '%s' "$battery" | jq -r '.percentage // empty' 2>/dev/null)"

        if [ -n "$temp" ] && awk -v t="$temp" -v m="$MAX_TEMP_C" 'BEGIN { exit !(t > m) }'; then
            alert_raise battery-hot "The phone's battery is hot: ${temp}°C (limit ${MAX_TEMP_C}°C). Move it somewhere cooler and uncovered."
        elif [ -n "$temp" ] && awk -v t="$temp" -v m="$MAX_TEMP_C" 'BEGIN { exit !(t <= m - 3) }'; then
            # Cleared only once it is 3 degrees under the limit, so it cannot flap around it.
            alert_clear battery-hot "The battery has cooled down (${temp}°C)."
        fi

        if [ "$plugged" = "UNPLUGGED" ]; then
            alert_raise unplugged "The phone is off the charger (battery ${level}%). It will stop when the battery runs out."
        elif [ -n "$plugged" ]; then
            alert_clear unplugged "The phone is charging again (battery ${level}%)."
        fi
    fi
fi

# --- storage -----------------------------------------------------------------------------------
free_mb="$(df -Pk "$HOME_DIR" 2>/dev/null | awk 'NR == 2 { print int($4 / 1024) }')"
if [ -n "$free_mb" ]; then
    if [ "$free_mb" -lt "$MIN_FREE_MB" ]; then
        alert_raise disk-low "Phone storage is almost full: ${free_mb} MB free (alert below ${MIN_FREE_MB} MB). The database and backups need room."
    elif [ "$free_mb" -ge $((MIN_FREE_MB + 512)) ]; then
        alert_clear disk-low "Phone storage is OK again (${free_mb} MB free)."
    fi
fi

# --- backups -----------------------------------------------------------------------------------
# A failing backup tells you itself; this catches the one that never ran at all (cron down, phone
# off on the scheduled day). Scheduled backups are bi-weekly, so the alert waits 15 days. No alert
# before the first success: there is nothing to compare with.
if [ -n "${BACKUP_AGE_RECIPIENT:-}${RESTIC_REPOSITORY:-}" ]; then
    last_backup="$(cat "$STATE_DIR/last-backup" 2>/dev/null || true)"
    if [ -n "$last_backup" ]; then
        backup_age_h=$((($(now) - last_backup) / 3600))
        if [ "$backup_age_h" -ge "$BACKUP_MAX_AGE_HOURS" ]; then
            alert_raise backup-stale "No successful backup for ${backup_age_h} hours (alert after ${BACKUP_MAX_AGE_HOURS}). Check ~/logs/backup.log, or run: hb-backup"
        else
            alert_clear backup-stale "Backups are up to date again."
        fi
    fi
fi

# --- the bot -----------------------------------------------------------------------------------
if body="$(curl -fsS -m 5 "$HEALTH_URL" 2>&1)"; then
    echo 0 > "$FAILS_FILE"

    # A different start time (now minus uptime) means the process was replaced since the last
    # check. Comparing uptimes instead would miss a crash of a bot younger than the 2-minute
    # check interval. The watchdog and deploy.sh mark their own restarts; any other restart
    # crashed and was revived by runit.
    uptime="$(printf '%s' "$body" | jq -r '.uptime_seconds // empty' 2>/dev/null)"
    if [ -n "$uptime" ]; then
        now_s="$(now)"
        start="$(awk -v n="$now_s" -v u="$uptime" 'BEGIN { printf "%d", n - u }')"
        last_start=""
        last_seen=""
        # Test first: a failing `< file` redirect is reported by the shell itself, not by read.
        [ -f "$STATE_DIR/bot-start" ] && read -r last_start last_seen < "$STATE_DIR/bot-start"
        drift=0
        [ -n "$last_start" ] && drift=$((start - last_start))
        [ "$drift" -lt 0 ] && drift=$((-drift))
        if [ "$drift" -ge 10 ]; then
            flag="$STATE_DIR/expect-restart"
            if [ -n "$(find "$flag" -mmin -10 2>/dev/null)" ]; then
                rm -f "$flag"
            else
                log "bot restarted by itself (started $last_start, now $start)"
                event bot-restart
                notify "🔄 The bot restarted on its own (the previous run had been up $(fmt_dur $((last_seen - last_start)))) and is healthy again. If this keeps happening, read ~/logs/bot/current."
            fi
        fi
        printf '%s %s\n' "$start" "$now_s" > "$STATE_DIR/bot-start"
    fi

    alert_clear bot "The bot is healthy again."
    exit 0
fi

fails="$(cat "$FAILS_FILE" 2>/dev/null || echo 0)"
fails=$((fails + 1))
echo "$fails" > "$FAILS_FILE"
reason="$(printf '%s' "$body" | head -n 1 | cut -c1-120)"
log "health check failed ($fails/$FAIL_THRESHOLD): $body"

if [ "$fails" -ge "$FAIL_THRESHOLD" ]; then
    echo 0 > "$FAILS_FILE"
    # `sv restart` also STARTS a service that was stopped on purpose (a `down` file, or
    # `sv down bot` during a cutover) — and a second poller on the same token gets 409s from
    # Telegram. Only touch a bot that runit believes should be running.
    if sv status bot 2>/dev/null | grep -q '^run:'; then
        log "restarting bot"
        touch "$STATE_DIR/expect-restart"
        sv restart bot || log "ERROR: sv restart bot failed"
        event watchdog-restart
        alert_raise bot "The bot stopped answering for $((FAIL_THRESHOLD * 2)) minutes and was restarted automatically. Last error: ${reason}"
    else
        log "bot is stopped on purpose (sv status: $(sv status bot 2>&1)) — not restarting"
        alert_raise bot "The bot is stopped, and it will not restart by itself. Start it with: sv up bot"
    fi
fi
exit 1
