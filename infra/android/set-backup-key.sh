#!/data/data/com.termux/files/usr/bin/sh
# Choose which age PUBLIC key encrypts your Telegram backups. Installed as ~/bin/hb-set-backup-key.
#
#   hb-set-backup-key age1...            save it (replaces the current one)
#   hb-set-backup-key age1...,age1...    two keys: either one can open the backups
#   hb-set-backup-key --remove           stop the Telegram backups
#   hb-set-backup-key                    show what is set
#
# The key pair is made on your own computer (age-keygen -o hb-backup-key.txt). Only the line
# "Public key: age1..." goes here. The private key (AGE-SECRET-KEY-...) must never be on the
# phone: it is the only thing that can open the backups, and it belongs in your password manager.
# A private key pasted here by mistake is refused and is never printed back.
#
# Exit codes: 0 done, 1 refused, 2 usage error.

set -u

HOME_DIR="${HOME:-/data/data/com.termux/files/home}"
ENV_FILE="${HB_ENV_FILE:-$HOME_DIR/.config/home-buddy/android.env}"

die() { echo "hb-set-backup-key: $*" >&2; exit "${2:-1}"; }
[ -f "$ENV_FILE" ] || die "settings file not found: $ENV_FILE (run bootstrap.sh first)" 2

current() { sed -n 's/^BACKUP_AGE_RECIPIENT=//p' "$ENV_FILE" | tail -n 1 | tr -d "\"' "; }

# short <key>: enough to recognise it, never the whole thing.
short() { printf '%s' "$1" | awk '{ printf "%s…%s", substr($0, 1, 12), substr($0, length($0) - 5) }'; }

write() { # write <value-or-empty>
    tmp="$ENV_FILE.tmp.$$"
    (
        umask 077
        grep -v '^BACKUP_AGE_RECIPIENT=' "$ENV_FILE" > "$tmp" || true
        printf 'BACKUP_AGE_RECIPIENT=%s\n' "$1" >> "$tmp"
    )
    chmod 600 "$tmp" && mv "$tmp" "$ENV_FILE" || { rm -f "$tmp"; die "could not write $ENV_FILE"; }
}

if [ "$#" -eq 0 ]; then
    value="$(current)"
    if [ -z "$value" ]; then
        echo "No backup key set: Telegram backups are off. Set one: hb-set-backup-key age1..."
    else
        n=0
        for k in $(printf '%s' "$value" | tr ',' ' '); do
            n=$((n + 1))
            echo "key $n: $(short "$k")"
        done
    fi
    exit 0
fi
[ "$#" -eq 1 ] || die "give one argument: the public key (see --help)" 2

case "$1" in
    -h | --help) sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    --remove)
        write ""
        echo "Removed. Telegram backups are off."
        exit 0 ;;
esac

# Check before anything else, and never print the argument back: it might be a private key.
for k in $(printf '%s' "$1" | tr ',' ' '); do
    case "$k" in
        AGE-SECRET-KEY-*)
            die "that is your PRIVATE key. Do not put it on the phone: keep it in your password manager. Use the line that starts with \"Public key:\" (it begins with age1)." ;;
        age1[a-z0-9]*) ;;
        *) die "that does not look like an age public key (it must start with age1)" ;;
    esac
    [ "${#k}" -ge 50 ] || die "that key is too short to be an age public key"
done

value="$(printf '%s' "$1" | tr -d ' ')"
write "$value"
n="$(printf '%s' "$value" | tr ',' '\n' | grep -c .)"
echo "Saved $n key(s). Test it now: hb-backup   (a file should arrive in your Telegram chat)"
exit 0
