# The VPS, in one page

Target box: **1 vCPU · 1 GB RAM · 10 GB NVMe · 500 GB transfer**, Debian/Ubuntu.

## What runs on it

| Process | Memory target | Why it is there |
| --- | --- | --- |
| `home-buddy-postgres-1` | ~150–250 MB | the ledger, tuned to 128 MB `shared_buffers`, 20 connections |
| `home-buddy-bot-1` | ~120–180 MB | aiogram long polling + `/healthz` on loopback |
| `home-buddy-gatus-1` | ~20–30 MB | two health checks, Telegram alerts |
| `home-buddy-backup-1` | burst | `pg_dump` + restic, once a day, then exits |
| docker + OS | ~200 MB | — |

Steady state should stay **under 700 MB RSS** and **under 3 GB disk**.

## Layout

```
/srv/home-buddy/
  compose.yaml        # from docker/compose.prod.yaml (synced by CI)
  .env                # secrets — the only file not in git
  gatus/config.yaml   # from infra/gatus/config.yaml (synced by CI)
  backups/            # scratch space; the dump is deleted after upload
```

## Day-to-day commands

```bash
cd /srv/home-buddy

docker compose ps                       # what is up
docker compose logs -f --tail=100 bot   # what the bot is saying
docker compose exec bot python scripts/healthcheck.py --http http://127.0.0.1:8080/healthz --db
docker stats --no-stream                # are we still under 700 MB?
df -h /                                  # are we still under 3 GB?
restic snapshots --tag postgres --last 3 # is the backup landing?
```

## Ports

Only SSH is open. Postgres has no published port at all, the bot's `/healthz` binds
`127.0.0.1:8080` inside its container, and Gatus reaches it over the compose network. There is no
reverse proxy because long polling needs no inbound HTTP; add Caddy only if a web app or webhook
appears later.

## Provisioning

`infra/bootstrap.sh` is idempotent and does the whole box: Docker + compose plugin, a `deploy`
user with the CI key, key-only SSH, `ufw` (SSH only), `unattended-upgrades`, `fail2ban`, 2 GB swap,
`/srv/home-buddy`, and a weekly image-prune cron.

```bash
sudo DEPLOY_PUBKEY="$(cat ci_key.pub)" ./infra/bootstrap.sh
```

## Backups

ADR 0003 has the reasoning; the mechanics are:

```bash
# nightly, in the sidecar
pg_dump --format=custom → /backups → restic backup --tag postgres → restic forget --prune

# restore drill (run it once, and after any backup change)
restic restore latest --target /tmp/restore
createdb scratch && pg_restore -d scratch /tmp/restore/backups/*.dump
psql scratch -c "select count(*) from transactions;"
dropdb scratch
```
