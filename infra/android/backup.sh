#!/data/data/com.termux/files/usr/bin/sh
# Nightly backup from cron (installed as ~/bin/hb-backup).
#
# A thin Termux wrapper around the repo's infra/backup.sh — the same pg_dump → restic → forget
# script the VPS sidecar runs, so there is one backup procedure, not two. This wrapper only adds
# what is phone-specific: load android.env, find the script inside the proot rootfs, ping
# Healthchecks.io (start / success / exit code), and clear old local dumps.
#
# Exit codes pass through from infra/backup.sh: 0 ok, 1 dump failed, 2 restic failed.

set -u

PREFIX="${PREFIX:-/data/data/com.termux/files/usr}"
HOME_DIR="${HOME:-/data/data/com.termux/files/home}"
ENV_FILE="${HB_ENV_FILE:-$HOME_DIR/.config/home-buddy/android.env}"
# proot-distro 5.x keeps containers under containers/<name>/rootfs; older releases used
# installed-rootfs/<name>. Pick whichever exists unless HB_ROOTFS is set.
if [ -z "${HB_ROOTFS:-}" ]; then
    for dir in "$PREFIX/var/lib/proot-distro/containers/debian/rootfs" \
        "$PREFIX/var/lib/proot-distro/installed-rootfs/debian"; do
        if [ -d "$dir" ]; then HB_ROOTFS="$dir"; break; fi
    done
fi
HB_ROOTFS="${HB_ROOTFS:-$PREFIX/var/lib/proot-distro/containers/debian/rootfs}"
SCRIPT="$HB_ROOTFS/opt/home-buddy/infra/backup.sh"

if [ ! -f "$ENV_FILE" ]; then
    echo "backup: $ENV_FILE is missing" >&2
    exit 1
fi
set -a
# shellcheck disable=SC1090
. "$ENV_FILE"
set +a

if [ ! -f "$SCRIPT" ]; then
    echo "backup: $SCRIPT not found — is the repo cloned inside proot?" >&2
    exit 1
fi

export BACKUP_DIR="${BACKUP_DIR:-$HOME_DIR/backups}"

hc() { # hc <suffix>
    [ -n "${HC_BACKUP_PING_URL:-}" ] || return 0
    curl -fsS -m 10 --retry 2 -o /dev/null "${HC_BACKUP_PING_URL}${1:-}" || true
}

hc /start
sh "$SCRIPT"
rc=$?

# infra/backup.sh removes its own dump after a successful upload; this only catches the
# "no RESTIC_REPOSITORY" and crashed-mid-run cases so the phone's storage cannot fill up.
find "$BACKUP_DIR" -name '*.dump' -mtime +3 -delete 2>/dev/null || true

if [ "$rc" -eq 0 ]; then
    hc ""
else
    hc "/$rc"
fi
exit "$rc"
