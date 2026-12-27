#!/data/data/com.termux/files/usr/bin/sh
# Send a message to you. Installed as ~/bin/hb-notify.
#
#   hb-notify "the bot restarted"
#   echo "multi-line text" | hb-notify
#   hb-notify --silent "daily summary"      # Telegram delivers it without a sound
#   hb-notify --document file.age "caption" # send a file (Telegram only, up to 50 MB)
#
# Channels (any that are configured are used):
#   Telegram  through the bot you already run. Sending needs no polling, so it never conflicts
#             with the running bot (only reading updates does). By default it reuses the token and
#             your id from the bot's own .env, so there is nothing new to configure:
#               token    TELEGRAM_BOT_TOKEN  (android.env ALERT_BOT_TOKEN overrides)
#               chat id  first of TELEGRAM_ADMIN_IDS  (android.env ALERT_CHAT_ID overrides)
#             Note: a bot can only message someone who has pressed Start in its chat once.
#   ntfy      push notification to the ntfy app, independent of Telegram. Off unless NTFY_TOPIC
#             is set in android.env. Pick a long, random topic name: anyone who knows it can read.
#             Text only: a --document goes to Telegram alone.
#
# Exit codes: 0 delivered on at least one channel, 1 every configured channel failed,
#             3 no channel configured (callers treat that as "nothing to deliver").

set -u

PREFIX="${PREFIX:-/data/data/com.termux/files/usr}"
HOME_DIR="${HOME:-/data/data/com.termux/files/home}"
ENV_FILE="${HB_ENV_FILE:-$HOME_DIR/.config/home-buddy/android.env}"

if [ -z "${HB_ROOTFS:-}" ]; then
    for dir in "$PREFIX/var/lib/proot-distro/containers/debian/rootfs" \
        "$PREFIX/var/lib/proot-distro/installed-rootfs/debian"; do
        if [ -d "$dir" ]; then HB_ROOTFS="$dir"; break; fi
    done
fi
BOT_ENV="${HB_BOT_ENV:-${HB_ROOTFS:-}/opt/home-buddy/.env}"

if [ -f "$ENV_FILE" ]; then
    set -a
    # shellcheck disable=SC1090
    . "$ENV_FILE"
    set +a
fi

SILENT=false
DOC=""
while [ "$#" -gt 0 ]; do
    case "$1" in
        --silent) SILENT=true; shift ;;
        --document)
            [ "$#" -ge 2 ] || { echo "hb-notify: --document needs a file" >&2; exit 2; }
            DOC="$2"; shift 2 ;;
        --) shift; break ;;
        *) break ;;
    esac
done

if [ "$#" -gt 0 ]; then
    TEXT="$*"
elif [ -n "$DOC" ]; then
    TEXT="" # a file needs no caption, and waiting on stdin would hang a cron job
else
    TEXT="$(cat)"
fi
[ -n "$TEXT" ] || [ -n "$DOC" ] || { echo "hb-notify: empty message" >&2; exit 2; }
if [ -n "$DOC" ]; then
    [ -f "$DOC" ] || { echo "hb-notify: no such file: $DOC" >&2; exit 2; }
    # Telegram captions are limited to 1024 characters.
    TEXT="$(printf '%s' "$TEXT" | cut -c1-1000)"
else
    # Telegram refuses messages over 4096 characters.
    TEXT="$(printf '%s' "$TEXT" | cut -c1-3900)"
fi

# env_value <file> <KEY>: read KEY=value without sourcing the file (it holds other secrets).
env_value() {
    [ -f "$1" ] || return 0
    sed -n "s/^$2=//p" "$1" | head -n 1 | tr -d "\"'" | tr -d '[:space:]'
}

TOKEN="${ALERT_BOT_TOKEN:-$(env_value "$BOT_ENV" TELEGRAM_BOT_TOKEN)}"
CHAT="${ALERT_CHAT_ID:-$(env_value "$BOT_ENV" TELEGRAM_ADMIN_IDS | cut -d, -f1)}"
API="${TELEGRAM_API_BASE:-https://api.telegram.org}"

configured=0
delivered=0

if [ -n "$TOKEN" ] && [ -n "$CHAT" ]; then
    configured=1
    # The URL holds the token, so it goes through stdin instead of the command line, where any
    # other process on the phone could read it from `ps`.
    if [ -n "$DOC" ]; then
        if printf 'url = "%s/bot%s/sendDocument"\n' "$API" "$TOKEN" \
            | curl -fsS -m 300 --retry 2 -K - -o /dev/null \
                --form-string "chat_id=$CHAT" \
                --form-string "caption=$TEXT" \
                --form-string "disable_notification=$SILENT" \
                -F "document=@$DOC"; then
            delivered=1
        else
            echo "hb-notify: Telegram upload failed" >&2
        fi
    elif printf 'url = "%s/bot%s/sendMessage"\n' "$API" "$TOKEN" \
        | curl -fsS -m 15 --retry 2 -K - -o /dev/null \
            --data-urlencode "chat_id=$CHAT" \
            --data-urlencode "text=$TEXT" \
            --data-urlencode "disable_notification=$SILENT"; then
        delivered=1
    else
        echo "hb-notify: Telegram delivery failed" >&2
    fi
fi

if [ -n "${NTFY_TOPIC:-}" ] && [ -z "$DOC" ]; then
    configured=1
    if curl -fsS -m 15 --retry 2 -o /dev/null \
        -H "Title: Home Buddy" \
        -H "Priority: $([ "$SILENT" = true ] && echo low || echo high)" \
        --data-raw "$TEXT" "${NTFY_SERVER:-https://ntfy.sh}/${NTFY_TOPIC}"; then
        delivered=1
    else
        echo "hb-notify: ntfy delivery failed" >&2
    fi
fi

if [ "$configured" -eq 0 ]; then
    echo "hb-notify: no channel configured (bot token/chat id or NTFY_TOPIC)" >&2
    exit 3
fi
[ "$delivered" -eq 1 ] || exit 1
exit 0
