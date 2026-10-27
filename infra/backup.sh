#!/bin/sh
# Nightly Postgres dump → restic, with retention.
#
# Runs inside the backup sidecar (docker/backup.Dockerfile) or on the host with the same
# environment. Everything is env-driven so the same script works for B2, S3 and R2:
#
#   PGHOST PGPORT PGUSER PGPASSWORD PGDATABASE
#   RESTIC_REPOSITORY RESTIC_PASSWORD [AWS_* | B2_*]
#   RESTIC_KEEP_DAILY (7) RESTIC_KEEP_WEEKLY (4)
#   RESTIC_LIMIT_UPLOAD (optional, e.g. 2000 = 2 MB/s — keeps the VPS inside its transfer budget)
#
# Exit codes: 0 ok, 1 dump failed, 2 restic failed. The container logs the failure and retries
# the next day; the dump file is removed either way so the 10 GB disk cannot fill up.

set -eu

BACKUP_DIR="${BACKUP_DIR:-/backups}"
STAMP="$(date +%Y-%m-%dT%H-%M-%S)"
DB="${PGDATABASE:-homebuddy}"
DUMP="${BACKUP_DIR}/${DB}-${STAMP}.dump"

log() { printf '%s %s\n' "$(date -Iseconds)" "$*"; }

mkdir -p "$BACKUP_DIR"

log "dump: ${DB} → ${DUMP}"
if ! pg_dump --format=custom --compress=6 --no-owner --no-privileges --file="$DUMP"; then
    log "ERROR: pg_dump failed"
    rm -f "$DUMP"
    exit 1
fi

SIZE="$(du -h "$DUMP" | cut -f1)"
log "dump ok (${SIZE})"

if [ -z "${RESTIC_REPOSITORY:-}" ]; then
    log "RESTIC_REPOSITORY is empty — keeping the dump locally only"
    exit 0
fi

LIMIT_ARGS=""
if [ -n "${RESTIC_LIMIT_UPLOAD:-}" ]; then
    LIMIT_ARGS="--limit-upload ${RESTIC_LIMIT_UPLOAD}"
fi

log "restic: backup → ${RESTIC_REPOSITORY}"
# shellcheck disable=SC2086
if ! restic backup "$DUMP" --tag postgres --host home-buddy $LIMIT_ARGS; then
    log "ERROR: restic backup failed"
    rm -f "$DUMP"
    exit 2
fi

log "restic: forget (daily=${RESTIC_KEEP_DAILY:-7}, weekly=${RESTIC_KEEP_WEEKLY:-4})"
restic forget \
    --tag postgres \
    --keep-daily "${RESTIC_KEEP_DAILY:-7}" \
    --keep-weekly "${RESTIC_KEEP_WEEKLY:-4}" \
    --prune || log "WARN: restic forget/prune failed (backup itself succeeded)"

rm -f "$DUMP"
log "done"
