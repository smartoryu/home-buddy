#!/data/data/com.termux/files/usr/bin/sh
# Bi-weekly backup, scheduled by cron at 02:30 (installed as ~/bin/hb-backup).
#
#   hb-backup              run now (manual runs always go)
#   hb-backup --scheduled  what cron runs every day at 02:30: a real backup only when the last
#                          success is at least BACKUP_MIN_INTERVAL_HOURS ago (default 336 = 14 days,
#                          i.e. bi-weekly). Daily tick + interval means a day the phone was off is
#                          caught up the next day instead of skipped.
#   hb-backup --keep       also leave the encrypted file on the phone and print its path (testing)
#
# Two independent destinations; each is used when it is configured in android.env:
#
#   Telegram   BACKUP_AGE_RECIPIENT=age1...   (no account, no card)
#              pg_dump → checked → encrypted with age → sent to your chat as a file.
#              The phone only ever holds the PUBLIC key, so neither a stolen phone nor someone
#              reading the chat can open a backup. Only the private key (kept by you, offline) can.
#              Telegram bots may send files up to 50 MB; this refuses to send anything over 45 MB.
#   restic     RESTIC_REPOSITORY=...          (Backblaze B2, Cloudflare R2, S3, ...)
#              the repo's own infra/backup.sh: pg_dump → restic → forget. One procedure for the
#              VPS and the phone.
#
# With neither configured it does nothing (the 08:00 summary says "NOT configured"): an
# unencrypted dump left lying around is not a backup.
#
# A success is recorded in ~/.cache/home-buddy/last-backup. The watchdog alerts when that gets
# older than BACKUP_MAX_AGE_HOURS (360 = 15 days), which also catches cron itself not running.
#
# Exit codes: 0 ok / nothing to do, 1 dump or encryption failed, 2 upload failed.

set -u

KEEP=false
SCHEDULED=false
for arg in "$@"; do
    case "$arg" in
        --keep) KEEP=true ;;
        --scheduled) SCHEDULED=true ;;
        -h | --help) sed -n '2,22p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "hb-backup: unknown option: $arg" >&2; exit 2 ;;
    esac
done

PREFIX="${PREFIX:-/data/data/com.termux/files/usr}"
HOME_DIR="${HOME:-/data/data/com.termux/files/home}"
ENV_FILE="${HB_ENV_FILE:-$HOME_DIR/.config/home-buddy/android.env}"
STATE_DIR="${HB_STATE_DIR:-$HOME_DIR/.cache/home-buddy}"
BIN_DIR="${HB_BIN_DIR:-$HOME_DIR/bin}"
NOTIFY="${HB_NOTIFY:-$BIN_DIR/hb-notify}"
# proot-distro 5.x keeps containers under containers/<name>/rootfs; older releases used
# installed-rootfs/<name>. Pick whichever exists unless HB_ROOTFS is set.
if [ -z "${HB_ROOTFS:-}" ]; then
    for dir in "$PREFIX/var/lib/proot-distro/containers/debian/rootfs" \
        "$PREFIX/var/lib/proot-distro/installed-rootfs/debian"; do
        if [ -d "$dir" ]; then HB_ROOTFS="$dir"; break; fi
    done
fi
HB_ROOTFS="${HB_ROOTFS:-$PREFIX/var/lib/proot-distro/containers/debian/rootfs}"
RESTIC_SCRIPT="$HB_ROOTFS/opt/home-buddy/infra/backup.sh"

if [ ! -f "$ENV_FILE" ]; then
    echo "backup: $ENV_FILE is missing" >&2
    exit 1
fi
# Keep what the caller exported (a test, or `BACKUP_AGE_RECIPIENT=... hb-backup`): the file only
# fills in what is not already set.
preset_age="${BACKUP_AGE_RECIPIENT:-}"
preset_restic="${RESTIC_REPOSITORY:-}"
set -a
# shellcheck disable=SC1090
. "$ENV_FILE"
set +a
[ -z "$preset_age" ] || BACKUP_AGE_RECIPIENT="$preset_age"
[ -z "$preset_restic" ] || RESTIC_REPOSITORY="$preset_restic"

export BACKUP_DIR="${BACKUP_DIR:-$HOME_DIR/backups}"
MAX_BYTES="${BACKUP_MAX_BYTES:-47185920}" # 45 MB: Telegram's bot limit is 50 MB
STAMP="$(date +%Y-%m-%dT%H-%M-%S)"
DB="${PGDATABASE:-homebuddy}"

log() { printf '%s %s\n' "$(date +%Y-%m-%dT%H:%M:%S)" "$*"; }
size_of() { du -h "$1" | cut -f1; }

telegram_wanted=false
restic_wanted=false
[ -n "${BACKUP_AGE_RECIPIENT:-}" ] && telegram_wanted=true
[ -n "${RESTIC_REPOSITORY:-}" ] && restic_wanted=true

if [ "$telegram_wanted" = false ] && [ "$restic_wanted" = false ]; then
    log "no backup destination configured (set BACKUP_AGE_RECIPIENT or RESTIC_REPOSITORY in android.env): nothing to do"
    exit 0
fi

mkdir -p "$BACKUP_DIR" "$STATE_DIR"

# Scheduled runs are bi-weekly: cron ticks daily at 02:30 and this gate decides.
MIN_INTERVAL_HOURS="${BACKUP_MIN_INTERVAL_HOURS:-336}"
if [ "$SCHEDULED" = true ]; then
    last="$(cat "$STATE_DIR/last-backup" 2>/dev/null || true)"
    case "$last" in
        '' | *[!0-9]*) ;;
        *)
            age_h=$((($(date +%s) - last) / 3600))
            if [ "$age_h" -lt "$MIN_INTERVAL_HOURS" ]; then
                log "scheduled run: last success ${age_h}h ago (interval ${MIN_INTERVAL_HOURS}h): not due yet"
                exit 0
            fi
            ;;
    esac
fi

DUMP="$BACKUP_DIR/$DB-$STAMP.dump"
ENCRYPTED="$DUMP.age"
cleanup() {
    rm -f "$DUMP"
    [ "$KEEP" = true ] || rm -f "$ENCRYPTED"
}
trap cleanup EXIT

rc=0
failure=""

# --- Telegram: encrypted file in your chat -----------------------------------------------------
if [ "$telegram_wanted" = true ]; then
    # age takes one -r per recipient; allow several, separated by commas or spaces, so a spare
    # key can open the same backups.
    recipients=""
    bad=""
    for r in $(printf '%s' "$BACKUP_AGE_RECIPIENT" | tr ',' ' '); do
        case "$r" in
            age1[a-z0-9]*) recipients="$recipients -r $r" ;;
            *) bad="$r" ;;
        esac
    done
    if [ -n "$bad" ]; then
        # Never echo the value back: a wrong paste could be a private key (AGE-SECRET-KEY-...).
        failure="BACKUP_AGE_RECIPIENT is not an age public key (it must start with age1). If you pasted a line starting with AGE-SECRET-KEY, that is the PRIVATE key: keep it safe and use the public key instead."
        rc=1
    elif ! command -v age >/dev/null 2>&1; then
        failure="age is not installed (pkg install age)"
        rc=1
    else
        log "telegram: dump $DB -> $DUMP"
        if ! pg_dump --format=custom --compress=6 --no-owner --no-privileges --file="$DUMP"; then
            failure="pg_dump failed"
            rc=1
        elif [ ! -s "$DUMP" ] || ! pg_restore --list "$DUMP" >/dev/null 2>&1; then
            # A dump that cannot even be listed would be a backup that cannot be restored.
            failure="the dump is empty or unreadable"
            rc=1
        else
            # shellcheck disable=SC2086
            if ! age $recipients -o "$ENCRYPTED" "$DUMP"; then
                failure="encryption failed"
                rc=1
            else
                bytes="$(wc -c < "$ENCRYPTED" | tr -d ' ')"
                if [ "$bytes" -gt "$MAX_BYTES" ]; then
                    failure="the encrypted backup is $(size_of "$ENCRYPTED"), over Telegram's limit. Set up RESTIC_REPOSITORY for a storage service instead."
                    rc=2
                else
                    sum="$(sha256sum "$ENCRYPTED" | cut -c1-12)"
                    log "telegram: sending $(size_of "$ENCRYPTED") ($sum)"
                    if "$NOTIFY" --silent --document "$ENCRYPTED" \
                        "🗄 Home Buddy backup $STAMP · $(size_of "$ENCRYPTED") · sha256 $sum · encrypted, only your private key opens it"; then
                        date +%s > "$STATE_DIR/last-backup"
                        log "telegram: delivered"
                    else
                        failure="could not upload the backup to Telegram"
                        rc=2
                    fi
                fi
            fi
        fi
    fi
    [ -z "$failure" ] || log "telegram: FAILED: $failure"
fi

# --- restic: storage service -------------------------------------------------------------------
if [ "$restic_wanted" = true ]; then
    if [ ! -f "$RESTIC_SCRIPT" ]; then
        log "restic: $RESTIC_SCRIPT not found: is the repo cloned inside proot?"
        failure="${failure:+$failure; }restic script missing"
        [ "$rc" -ne 0 ] || rc=1
    else
        sh "$RESTIC_SCRIPT"
        r=$?
        if [ "$r" -eq 0 ]; then
            date +%s > "$STATE_DIR/last-backup"
        else
            failure="${failure:+$failure; }restic backup failed (exit $r)"
            [ "$rc" -ne 0 ] || rc="$r"
        fi
    fi
fi

# Stale local dumps, from older versions of this script that kept an unencrypted copy.
find "$BACKUP_DIR" -name '*.dump' -mtime +3 -delete 2>/dev/null || true

if [ "$rc" -ne 0 ]; then
    if [ -x "$NOTIFY" ]; then
        "$NOTIFY" "🔴 Backup failed: $failure. Details: ~/logs/backup.log" || true
    fi
    exit "$rc"
fi
[ "$KEEP" = true ] && [ -f "$ENCRYPTED" ] && echo "kept: $ENCRYPTED"
exit 0
