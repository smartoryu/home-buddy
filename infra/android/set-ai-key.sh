#!/data/data/com.termux/files/usr/bin/sh
# Add, replace or remove an AI provider key in the bot's .env. Installed as ~/bin/hb-set-ai-key.
#
#   hb-set-ai-key                       list the providers and which ones have a key
#   hb-set-ai-key deepseek              ask for the key (typing is hidden), check it, save, restart
#   hb-set-ai-key deepseek --remove     delete the key, restart
#
# From the Mac, either log in and run it, or pipe the key so it never appears on screen:
#   ssh hb-phone                        then: hb-set-ai-key deepseek
#   pbpaste | ssh hb-phone 'bash -lc "hb-set-ai-key deepseek"'
#
# Options: --no-verify   save without asking the provider whether the key works
#          --no-restart  save, but leave the running bot alone (it picks the key up on next start)
#
# The key is never put on a command line (where `ps` would show it) and never printed. Before it
# is saved, the provider is asked to list its models with it: a rejected key (401/403) leaves .env
# untouched. Providers and their key names come from packages/hb-ai/providers.toml, the same file
# the bot reads, so a new provider there works here with no change.
#
# Exit codes: 0 done, 1 key rejected / check failed / bot unhealthy after restart, 2 usage error.

set -u

PREFIX="${PREFIX:-/data/data/com.termux/files/usr}"
HOME_DIR="${HOME:-/data/data/com.termux/files/home}"
STATE_DIR="${HB_STATE_DIR:-$HOME_DIR/.cache/home-buddy}"
BOT_LOG="${HB_BOT_LOG:-$HOME_DIR/logs/bot/current}"
HEALTH_URL="${HEALTH_URL:-http://127.0.0.1:8080/healthz}"
export SVDIR="${SVDIR:-$PREFIX/var/service}"

if [ -z "${HB_ROOTFS:-}" ]; then
    for dir in "$PREFIX/var/lib/proot-distro/containers/debian/rootfs" \
        "$PREFIX/var/lib/proot-distro/installed-rootfs/debian"; do
        if [ -d "$dir" ]; then HB_ROOTFS="$dir"; break; fi
    done
fi
BOT_ENV="${HB_BOT_ENV:-${HB_ROOTFS:-}/opt/home-buddy/.env}"
REPO="$(dirname "$BOT_ENV")"

die() { echo "hb-set-ai-key: $*" >&2; exit "${2:-1}"; }
say() { echo "$*" >&2; }

[ -f "$BOT_ENV" ] || die "the bot's settings file was not found: $BOT_ENV" 2

# The providers file: AI_PROVIDERS_FILE from .env (relative to the repo), else the default.
pf="$(sed -n 's/^AI_PROVIDERS_FILE=//p' "$BOT_ENV" | head -n 1 | tr -d "\"'")"
case "$pf" in
    "") pf="$REPO/packages/hb-ai/providers.toml" ;;
    /*) ;;
    *) pf="$REPO/$pf" ;;
esac
PROVIDERS_FILE="${HB_PROVIDERS_FILE:-$pf}"
[ -f "$PROVIDERS_FILE" ] || die "provider list not found: $PROVIDERS_FILE" 2

# providers: one line per provider, "name|base_url|model|key_variable".
providers() {
    awk '
        function emit() {
            if (name == "") return
            if (keyenv == "") { keyenv = toupper(name); gsub(/-/, "_", keyenv); keyenv = keyenv "_API_KEY" }
            print name "|" base "|" model "|" keyenv
        }
        function val(line) { sub(/^[^=]*=[ \t]*/, "", line); sub(/[ \t]*#.*$/, "", line); gsub(/"/, "", line); return line }
        /^\[providers\.[A-Za-z0-9_-]+\][ \t]*$/ {
            emit(); name = $0; sub(/^\[providers\./, "", name); sub(/\].*$/, "", name)
            base = ""; model = ""; keyenv = ""; next
        }
        /^\[/ { emit(); name = ""; next }
        name != "" && /^base_url[ \t]*=/ { base = val($0) }
        name != "" && /^model[ \t]*=/ { model = val($0) }
        name != "" && /^api_key_env[ \t]*=/ { keyenv = val($0) }
        END { emit() }
    ' "$PROVIDERS_FILE"
}

current_value() { # current_value <VAR>: the saved value, never printed in full
    sed -n "s/^$1=//p" "$BOT_ENV" | tail -n 1 | tr -d "\"'" | tr -d '[:space:]'
}

list() {
    echo "AI provider keys in $BOT_ENV:"
    providers | while IFS='|' read -r name _base model var; do
        value="$(current_value "$var")"
        if [ -n "$value" ]; then
            state="set (ends in …$(printf '%s' "$value" | tail -c 4))"
        else
            state="not set"
        fi
        printf '  %-11s %-20s %s   model %s\n' "$name" "$var" "$state" "$model"
    done
    echo
    echo "The bot uses the first provider in the routing order that has a key; the rest are fallbacks."
    echo "Add one:  hb-set-ai-key <provider>"
}

# --- arguments ---------------------------------------------------------------------------------
PROVIDER=""
REMOVE=false
VERIFY=true
RESTART=true
for arg in "$@"; do
    case "$arg" in
        --remove) REMOVE=true ;;
        --no-verify) VERIFY=false ;;
        --no-restart) RESTART=false ;;
        -h | --help) sed -n '2,20p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        -*) die "unknown option: $arg (see --help)" 2 ;;
        *) [ -z "$PROVIDER" ] || die "one provider at a time" 2; PROVIDER="$arg" ;;
    esac
done

if [ -z "$PROVIDER" ]; then
    list
    exit 0
fi

line="$(providers | awk -F'|' -v p="$PROVIDER" '$1 == p')"
if [ -z "$line" ]; then
    say "Unknown provider \"$PROVIDER\". Known: $(providers | cut -d'|' -f1 | tr '\n' ' ')"
    exit 2
fi
BASE="$(echo "$line" | cut -d'|' -f2)"
MODEL="$(echo "$line" | cut -d'|' -f3)"
VAR="$(echo "$line" | cut -d'|' -f4)"

# --- read the key ------------------------------------------------------------------------------
KEY=""
if [ "$REMOVE" = false ]; then
    if [ -t 0 ]; then
        printf 'Paste the %s key, then press Enter (it will not show): ' "$PROVIDER" >&2
        trap 'stty echo 2>/dev/null' EXIT INT TERM
        stty -echo 2>/dev/null
        IFS= read -r KEY || true
        stty echo 2>/dev/null
        trap - EXIT INT TERM
        echo >&2
    else
        IFS= read -r KEY || true
    fi
    # Drop spaces and line endings a copy-paste brings along. tr reads it on stdin, not argv.
    KEY="$(printf '%s' "$KEY" | tr -d '[:space:]')"
    [ -n "$KEY" ] || die "no key given" 2
    # .env is sourced by a shell, so only allow characters that cannot break out of the line.
    case "$KEY" in
        *[!A-Za-z0-9._:+=/-]*) die "that does not look like an API key (unexpected characters)" ;;
    esac
    [ "${#KEY}" -ge 16 ] || die "that key is too short to be real (${#KEY} characters)"

    if [ "$KEY" = "$(current_value "$VAR")" ]; then
        say "That is already the saved $PROVIDER key. Nothing changed."
        exit 0
    fi
fi

# --- check the key with the provider -----------------------------------------------------------
if [ "$REMOVE" = false ] && [ "$VERIFY" = true ]; then
    case "$BASE" in
        http://localhost*)
            say "Skipping the check: $PROVIDER points at a local server ($BASE)." ;;
        *)
            say "Checking the key with $PROVIDER…"
            tmp="$(mktemp)"
            # The Authorization header goes through curl's config on stdin, not the command line.
            code="$(printf 'header = "Authorization: Bearer %s"\n' "$KEY" \
                | curl -sS -m 20 -K - -o "$tmp" -w '%{http_code}' "${BASE%/}/models" 2>/dev/null)"
            case "$code" in
                200)
                    if command -v jq >/dev/null 2>&1 \
                        && ! jq -e --arg m "$MODEL" \
                            '[.data[]?.id, .models[]?.name] | map(select(. != null) | sub("^models/"; "")) | index($m)' \
                            "$tmp" >/dev/null 2>&1; then
                        say "Key accepted, but $PROVIDER does not list the model \"$MODEL\" for it."
                        say "Saving anyway; if the bot cannot use it, check the model in providers.toml."
                    else
                        say "Key accepted by $PROVIDER."
                    fi ;;
                401 | 403)
                    rm -f "$tmp"
                    die "$PROVIDER rejected the key (HTTP $code). Nothing was saved. Copy it again from the provider's dashboard." ;;
                400)
                    # Gemini answers a bad key with 400 and API_KEY_INVALID rather than 401.
                    if grep -qiE 'api[ _-]?key' "$tmp" 2>/dev/null; then
                        rm -f "$tmp"
                        die "$PROVIDER rejected the key (HTTP 400: invalid API key). Nothing was saved. Copy it again from the provider's dashboard."
                    fi
                    rm -f "$tmp"
                    die "$PROVIDER answered HTTP 400. Nothing was saved. To save without checking: --no-verify" ;;
                000)
                    rm -f "$tmp"
                    die "could not reach $PROVIDER (no internet?). Nothing was saved. To save without checking: --no-verify" ;;
                *)
                    rm -f "$tmp"
                    die "$PROVIDER answered HTTP $code. Nothing was saved. To save without checking: --no-verify" ;;
            esac
            rm -f "$tmp" ;;
    esac
fi

# --- write .env atomically ---------------------------------------------------------------------
if [ "$REMOVE" = true ] && [ -z "$(current_value "$VAR")" ]; then
    say "There is no $PROVIDER key to remove."
    exit 0
fi
tmp="$BOT_ENV.tmp.$$"
(
    umask 077
    grep -v "^$VAR=" "$BOT_ENV" > "$tmp" || true
    # printf is a shell builtin: the key does not appear in the process list.
    [ "$REMOVE" = true ] || printf '%s=%s\n' "$VAR" "$KEY" >> "$tmp"
)
chmod 600 "$tmp" && mv "$tmp" "$BOT_ENV" || { rm -f "$tmp"; die "could not write $BOT_ENV"; }
KEY=""
if [ "$REMOVE" = true ]; then
    say "Removed $VAR."
else
    say "Saved $VAR."
fi

# --- restart the bot so it uses the change -----------------------------------------------------
if [ "$RESTART" = false ]; then
    say "Not restarting (--no-restart). The bot uses the change on its next start: sv restart bot"
    exit 0
fi
if ! sv status bot 2>/dev/null | grep -q '^run:'; then
    say "The bot is not running, so it will use the change when you start it: sv up bot"
    exit 0
fi

lines_before=0
[ -f "$BOT_LOG" ] && lines_before="$(wc -l < "$BOT_LOG")"
mkdir -p "$STATE_DIR" && touch "$STATE_DIR/expect-restart" # not a crash, the watchdog stays quiet
say "Restarting the bot…"
sv restart bot >/dev/null 2>&1 || die "sv restart bot failed"

healthy=false
waited=0
while [ "$waited" -lt 90 ]; do
    sleep 3
    waited=$((waited + 3))
    if curl -fsS -m 5 -o /dev/null "$HEALTH_URL" 2>/dev/null; then healthy=true; break; fi
done
[ "$healthy" = true ] || die "the bot did not come back healthy within 90 s. Read: tail ~/logs/bot/current"

# The bot logs these lines at startup when it ends up with no usable AI provider.
new_log=""
[ -f "$BOT_LOG" ] && new_log="$(tail -n +"$((lines_before + 1))" "$BOT_LOG")"
if printf '%s' "$new_log" | grep -qE 'no AI provider configured|AI disabled'; then
    if [ "$REMOVE" = true ]; then
        say "Bot is healthy. AI is now off (no provider has a key): receipts need manual entry."
    else
        say "Bot is healthy, but it says AI is still disabled. Read: tail ~/logs/bot/current"
        exit 1
    fi
else
    say "Bot is healthy and AI is on."
fi
exit 0
