#!/data/data/com.termux/files/usr/bin/sh
# Nightly backup from cron (installed as ~/bin/hb-backup).
#
# A thin Termux wrapper around the repo's infra/backup.sh — the same pg_dump → restic → forget
# script the VPS sidecar runs, so there is one backup procedure, not two. This wrapper only adds
# what is phone-specific: load android.env, find the script inside the proot rootfs, tell you
# when it fails (hb-notify), and clear old local dumps.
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

sh "$SCRIPT"
rc=$?

# infra/backup.sh removes its own dump after a successful upload; this only catches the
# "no RESTIC_REPOSITORY" and crashed-mid-run cases so the phone's storage cannot fill up.
find "$BACKUP_DIR" -name '*.dump' -mtime +3 -delete 2>/dev/null || true

if [ "$rc" -ne 0 ] && [ -x "${HB_BIN_DIR:-$HOME_DIR/bin}/hb-notify" ]; then
    "${HB_BIN_DIR:-$HOME_DIR/bin}/hb-notify" "🔴 Last night's backup failed (exit $rc: 1 = database dump, 2 = upload). Details: ~/logs/backup.log" || true
fi
exit "$rc"
