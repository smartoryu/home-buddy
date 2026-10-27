# ADR 0003 — Backups: nightly pg_dump, off-box, restorable

- **Status:** accepted (2026-10-27)
- **Affects:** `docker/compose.prod.yaml`, `docker/backup.Dockerfile`, `infra/backup.sh`

## Context

The ledger is the only irreplaceable data in the project: a receipt photo can be re-photographed,
a report can be regenerated, but a month of household expenses cannot be reconstructed. The box is
a single 1 vCPU / 1 GB / 10 GB VPS with no managed database and no second node.

The options that were on the table:

1. **WAL archiving / PITR** (pgBackRest, `archive_command` + restic). Best RPO (seconds), but it
   needs continuous shipping, more disk, and a restore path that is easy to get wrong on a box
   with 1 GB of RAM.
2. **Logical dump, nightly, to off-box storage.** RPO of up to 24 h, RTO of minutes, and the
   restore procedure is one command anyone can follow.
3. **Provider snapshot of the whole VPS.** Coarse, opaque, and it restores the *machine*, not the
   database — a bad migration would come back with the snapshot.

For a household ledger, losing at most the last day of entries is acceptable; losing the last
*six months* because a restore was never tested is not.

## Decision

1. **`pg_dump --format=custom` nightly**, in a sidecar container (`docker/backup.Dockerfile`:
   Alpine + `restic` + `postgresql17-client`, ~40 MB). It runs once at container start — so a fresh
   deploy proves the pipeline — then every 24 h.
2. **`restic` to off-box object storage** (Backblaze B2, S3 or R2 — the same script, env-driven),
   `--tag postgres`, with `RESTIC_LIMIT_UPLOAD` available to keep the 500 GB transfer budget safe.
3. **Retention: 7 daily + 4 weekly**, `restic forget --prune` in the same run. That is ~11
   snapshots of a database that is a few MB today — comfortably inside 10 GB even with growth.
4. **The dump never stays local beyond the run.** It is removed on success *and* on failure, so a
   broken restic configuration cannot fill the disk and take Postgres down with it.
5. **A restore is a documented, executed drill** (`docs/deploy-vps.md`): `restic restore latest`
   into a scratch database, compare `select count(*)` on `transactions`, then drop the scratch
   database. Performed once at setup, and again after any change to the backup script.
6. **No backup monitoring daemon.** Gatus watches the bot; backup freshness is checked by the
   restore drill and by `restic snapshots` in the runbook. Adding a monitoring agent to a 1 GB box
   to watch a nightly cron is not a good trade.

## Consequences

- Worst case loss is one day of entries; worst case recovery is "provision a VPS, install Docker,
   `restic restore`, `docker compose up`" — roughly 15 minutes, documented step by step.
- Point-in-time recovery is explicitly *not* available. If that changes (business data, multiple
  households, compliance), the upgrade path is pgBackRest with WAL archiving to the same restic
  repository — no application change, only infrastructure.
- Receipt images are **not** in the backup: they live in Telegram, referenced by `file_id`. The
  ledger row and its hash are what matter; the image can be re-fetched from Telegram as long as
  the chat exists. This keeps the dump small and the transfer bill near zero.
- The backup sidecar is visible in `docker stats` and in the compose file, so "do we have backups?"
  is answered by reading the repo rather than by remembering.
