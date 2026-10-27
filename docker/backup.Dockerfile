# syntax=docker/dockerfile:1
#
# Backup sidecar: pg_dump + restic, nothing else. Pinned Alpine so the image stays ~40 MB and the
# whole thing fits the 10 GB disk on the target VPS.
#
#   docker build -f docker/backup.Dockerfile -t home-buddy/backup .

FROM alpine:3.22

RUN apk add --no-cache restic postgresql17-client tzdata \
    && rm -rf /var/cache/apk/*

ENV TZ=Asia/Jakarta \
    BACKUP_DIR=/backups \
    PGDATA_DIR=/var/lib/postgresql/data

COPY infra/backup.sh /usr/local/bin/backup.sh
RUN chmod +x /usr/local/bin/backup.sh

# Runs immediately (so a fresh deploy proves the pipeline works) then daily.
CMD ["/bin/sh", "-c", "while true; do /usr/local/bin/backup.sh || echo 'backup failed'; sleep 86400; done"]
