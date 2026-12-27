#!/data/data/com.termux/files/usr/bin/sh
# Add, replace or remove an AI provider key in the bot's .env. Installed as ~/bin/hb-set-ai-key.
#
#   hb-set-ai-key                       list the providers and which ones have a key
#   hb-set-ai-key deepseek              ask for the key (typing is hidden), check it, save, restart
#   hb-set-ai-key deepseek --remove     delete the key (and any custom address/model), restart
#
# A third-party service that gives you its own base URL and model (an OpenAI-compatible gateway)
# goes in an existing provider slot with overrides. The slot decides vision support and routing;
# "openai" is the safe generic choice (this is an AI model name, not an OpenAI key):
#   hb-set-ai-key openai --base-url https://their-host.example/v1 --model their-model-name
# That writes AI_BASE_URL_OVERRIDES and AI_MODEL_OVERRIDES (JSON) in the bot's .env, the same two
# settings the bot reads, and checks the key against that address and model. Later runs reuse the
# saved address/model; pass --base-url / --model again to change them.
#
# From the Mac, either log in and run it, or pipe the key so it never appears on screen:
#   ssh hb-phone                        then: hb-set-ai-key deepseek
#   pbpaste | ssh hb-phone 'bash -lc "hb-set-ai-key deepseek"'
#
# Options: --base-url URL  use this address instead of the provider's built-in one (custom gateway)
#          --model NAME    use this model instead of the provider's default (custom gateway)
#          --no-verify     save without asking the provider whether the key works
#          --no-restart    save, but leave the running bot alone (it picks the key up on next start)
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

env_raw() { # env_raw <VAR>: the line's value with surrounding quotes removed, otherwise untouched
    raw="$(sed -n "s/^$1=//p" "$BOT_ENV" | tail -n 1)"
    case "$raw" in
        \'*\') raw="${raw#\'}"; raw="${raw%\'}" ;;
        \"*\") raw="${raw#\"}"; raw="${raw%\"}" ;;
    esac
    printf '%s' "$raw"
}

override_for() { # override_for <AI_*_OVERRIDES> <provider>: its value from that JSON, if any
    raw="$(env_raw "$1")"
    [ -n "$raw" ] || return 0
    printf '%s' "$raw" | jq -r --arg k "$2" '.[$k] // empty' 2>/dev/null || true
}

override_merge() { # override_merge <VAR> <provider> <value-or-empty-to-remove>: prints new JSON
    cur="$(env_raw "$1")"
    printf '%s' "$cur" | jq -e 'type == "object"' >/dev/null 2>&1 || cur='{}'
    if [ -z "$3" ]; then
        printf '%s' "$cur" | jq -c --arg k "$2" 'del(.[$k])'
    else
        printf '%s' "$cur" | jq -c --arg k "$2" --arg v "$3" '. + {($k): $v}'
    fi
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
        ovr_model="$(override_for AI_MODEL_OVERRIDES "$name")"
        ovr_base="$(override_for AI_BASE_URL_OVERRIDES "$name")"
        note=""
        [ -n "$ovr_base" ] && note="   (custom base: $ovr_base)"
        printf '  %-11s %-20s %s   model %s%s\n' "$name" "$var" "$state" "${ovr_model:-$model}" "$note"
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
BASE_OPT=""
MODEL_OPT=""
while [ "$#" -gt 0 ]; do
    case "$1" in
        --remove) REMOVE=true ;;
        --no-verify) VERIFY=false ;;
        --no-restart) RESTART=false ;;
        --base-url | --model)
            [ "$#" -ge 2 ] || die "$1 needs a value" 2
            if [ "$1" = "--base-url" ]; then BASE_OPT="$2"; else MODEL_OPT="$2"; fi
            shift ;;
        -h | --help) sed -n '2,29p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        -*) die "unknown option: $1 (see --help)" 2 ;;
        *) [ -z "$PROVIDER" ] || die "one provider at a time" 2; PROVIDER="$1" ;;
    esac
    shift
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

# Validate the overrides before anything else. .env is single-quoted and sourced by a shell, and
# the URL ends up inside JSON: keep it to characters that are safe in both.
if [ -n "$BASE_OPT" ]; then
    printf '%s' "$BASE_OPT" | grep -Eq '^https?://[A-Za-z0-9._~:/?#@!$&()*+,;=%-]+$' \
        || die "--base-url must be an http:// or https:// address without spaces or quotes" 2
    BASE_OPT="$(printf '%s' "$BASE_OPT" | sed 's:/*$::')"
fi
if [ -n "$MODEL_OPT" ]; then
    printf '%s' "$MODEL_OPT" | grep -Eq '^[A-Za-z0-9._:/@+-]+$' \
        || die "--model may only contain letters, digits and . _ : / @ + -" 2
fi

# The address and model actually used: an explicit option, else a saved override, else the TOML.
EFF_BASE="${BASE_OPT:-$(override_for AI_BASE_URL_OVERRIDES "$PROVIDER")}"
EFF_BASE="${EFF_BASE:-$BASE}"
EFF_MODEL="${MODEL_OPT:-$(override_for AI_MODEL_OVERRIDES "$PROVIDER")}"
EFF_MODEL="${EFF_MODEL:-$MODEL}"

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

    if [ "$KEY" = "$(current_value "$VAR")" ] && [ -z "$BASE_OPT" ] && [ -z "$MODEL_OPT" ]; then
        say "That is already the saved $PROVIDER key. Nothing changed."
        exit 0
    fi
fi

# --- check the key with the provider -----------------------------------------------------------
if [ "$REMOVE" = false ] && [ "$VERIFY" = true ]; then
    case "$EFF_BASE" in
        http://localhost*)
            say "Skipping the check: the address is a local server ($EFF_BASE)." ;;
        *)
            say "Checking the key at ${EFF_BASE} (model $EFF_MODEL)…"
            tmp="$(mktemp)"
            # The Authorization header goes through curl's config on stdin, not the command line.
            code="$(printf 'header = "Authorization: Bearer %s"\n' "$KEY" \
                | curl -sS -m 20 -K - -o "$tmp" -w '%{http_code}' "${EFF_BASE%/}/models" 2>/dev/null)"
            case "$code" in
                200)
                    if command -v jq >/dev/null 2>&1 \
                        && ! jq -e --arg m "$EFF_MODEL" \
                            '[.data[]?.id, .models[]?.name] | map(select(. != null) | sub("^models/"; "")) | index($m)' \
                            "$tmp" >/dev/null 2>&1; then
                        say "Key accepted, but the list from $EFF_BASE does not include \"$EFF_MODEL\"."
                        say "Saving anyway; check the model name with your provider (--model) if the bot cannot use it."
                    else
                        say "Key accepted."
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
                    die "$EFF_BASE answered HTTP 400. Nothing was saved. To save without checking: --no-verify" ;;
                000)
                    rm -f "$tmp"
                    die "could not reach $EFF_BASE (no internet?). Nothing was saved. To save without checking: --no-verify" ;;
                *)
                    rm -f "$tmp"
                    die "$EFF_BASE answered HTTP $code. Nothing was saved. To save without checking: --no-verify" ;;
            esac
            rm -f "$tmp" ;;
    esac
fi

# --- write .env atomically ---------------------------------------------------------------------
if [ "$REMOVE" = true ] && [ -z "$(current_value "$VAR")" ]; then
    say "There is no $PROVIDER key to remove."
    exit 0
fi
# The overrides to write alongside the key. On removal, drop this provider's entries; other
# providers' entries are kept.
if [ "$REMOVE" = true ]; then
    NEW_BASE_OVR="$(override_merge AI_BASE_URL_OVERRIDES "$PROVIDER" "")"
    NEW_MODEL_OVR="$(override_merge AI_MODEL_OVERRIDES "$PROVIDER" "")"
else
    if [ -n "$BASE_OPT" ]; then NEW_BASE_OVR="$(override_merge AI_BASE_URL_OVERRIDES "$PROVIDER" "$BASE_OPT")"
    else NEW_BASE_OVR="$(env_raw AI_BASE_URL_OVERRIDES)"; fi
    if [ -n "$MODEL_OPT" ]; then NEW_MODEL_OVR="$(override_merge AI_MODEL_OVERRIDES "$PROVIDER" "$MODEL_OPT")"
    else NEW_MODEL_OVR="$(env_raw AI_MODEL_OVERRIDES)"; fi
fi
tmp="$BOT_ENV.tmp.$$"
(
    umask 077
    grep -v -e "^$VAR=" -e '^AI_BASE_URL_OVERRIDES=' -e '^AI_MODEL_OVERRIDES=' "$BOT_ENV" > "$tmp" || true
    # printf is a shell builtin: the key does not appear in the process list.
    [ "$REMOVE" = true ] || printf '%s=%s\n' "$VAR" "$KEY" >> "$tmp"
    # Single-quoted: JSON holds double quotes, and .env is read by a shell.
    [ -z "$NEW_BASE_OVR" ] || [ "$NEW_BASE_OVR" = "{}" ] || printf "AI_BASE_URL_OVERRIDES='%s'\n" "$NEW_BASE_OVR" >> "$tmp"
    [ -z "$NEW_MODEL_OVR" ] || [ "$NEW_MODEL_OVR" = "{}" ] || printf "AI_MODEL_OVERRIDES='%s'\n" "$NEW_MODEL_OVR" >> "$tmp"
)
chmod 600 "$tmp" && mv "$tmp" "$BOT_ENV" || { rm -f "$tmp"; die "could not write $BOT_ENV"; }
KEY=""
if [ "$REMOVE" = true ]; then
    say "Removed $VAR (and any custom address or model for $PROVIDER)."
else
    say "Saved $VAR."
    [ -z "$BASE_OPT" ] || say "Custom address saved: $BASE_OPT"
    [ -z "$MODEL_OPT" ] || say "Model saved: $MODEL_OPT"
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
