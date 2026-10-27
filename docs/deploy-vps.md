# Deploying to a VPS

The target is a **1 vCPU / 1 GB RAM / 10 GB NVMe** box. The goal is one command to deploy, one
command to roll back, and a restore you have actually performed once.

```
GitHub Actions ──build──▶ GHCR ──ssh──▶ VPS
                                        ├── postgres   (no published port)
                                        ├── bot        (long polling, /healthz on loopback)
                                        ├── gatus      (2 checks → Telegram)
                                        └── backup     (pg_dump → restic, daily)
```

## 1. Prerequisites

- A fresh Debian 12 or Ubuntu 24.04 VPS and its root password (or your provider's console).
- A GitHub repository for this project with push access.
- An SSH key pair for deploys. Generate one **without a passphrase** — CI cannot type one:

  ```bash
  ssh-keygen -t ed25519 -C "home-buddy-ci" -f ~/.ssh/home_buddy_ci -N ""
  ```

- The bot token from [`docs/setup-telegram.md`](setup-telegram.md).
- Object storage for backups (Backblaze B2, S3 or Cloudflare R2) and a restic password
  (`openssl rand -base64 24`). Without it the dump stays on the box — which is not a backup.

## 2. Provision the box

Copy the repo's `infra/` directory to the server (or clone the repo), then:

```bash
sudo DEPLOY_PUBKEY="$(cat ~/.ssh/home_buddy_ci.pub)" ./infra/bootstrap.sh
```

It installs Docker + compose, creates the `deploy` user with that key, disables password SSH,
allows only SSH through `ufw`, enables unattended upgrades and fail2ban, adds 2 GB of swap,
creates `/srv/home-buddy`, and adds a weekly image-prune cron. Re-running it is safe.

Verify from your laptop:

```bash
ssh -i ~/.ssh/home_buddy_ci deploy@<host> 'docker --version && docker compose version'
```

## 3. Fill in `/srv/home-buddy/.env`

```bash
ssh -i ~/.ssh/home_buddy_ci deploy@<host>
cd /srv/home-buddy
cp /path/to/repo/.env.example .env
$EDITOR .env        # chmod 600 .env
```

The production values that differ from local development:

```ini
# --- telegram ---------------------------------------------------------------
TELEGRAM_BOT_TOKEN=8123456789:AAH...
TELEGRAM_OWNER_CHAT_ID=123456789        # used by Gatus for alerts

# --- database (compose injects DATABASE_URL for the bot) --------------------
POSTGRES_USER=homebuddy
POSTGRES_PASSWORD=<openssl rand -hex 24>
POSTGRES_DB=homebuddy

# --- ai ---------------------------------------------------------------------
DEEPSEEK_API_KEY=...                    # or GEMINI_API_KEY / OPENAI_API_KEY
AI_PROVIDERS_FILE=packages/hb-ai/providers.toml

# --- backups ----------------------------------------------------------------
RESTIC_REPOSITORY=s3:https://s3.us-west-004.backblazeb2.com/home-buddy-backups
RESTIC_PASSWORD=<openssl rand -base64 24>
B2_ACCOUNT_ID=...
B2_ACCOUNT_KEY=...                      # or AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY for S3/R2
RESTIC_LIMIT_UPLOAD=2000                # KB/s, keeps the 500 GB transfer budget comfortable

# --- behaviour --------------------------------------------------------------
DEFAULT_TIMEZONE=Asia/Jakarta
DEFAULT_CURRENCY=IDR
LOG_LEVEL=INFO
```

Never put these in git and never pass them as GitHub Actions secrets: the VPS `.env` is the only
place model keys live.

## 4. First deploy (by hand, once)

CI can only pull a private image if the box is logged in:

```bash
echo <GHCR_PAT_with_read:packages> | docker login ghcr.io -u <github-user> --password-stdin
```

Then copy the compose file and monitor config — after the first CI run they are synced
automatically:

```bash
scp docker/compose.prod.yaml deploy@<host>:/srv/home-buddy/compose.yaml
ssh deploy@<host> 'mkdir -p /srv/home-buddy/gatus'
scp infra/gatus/config.yaml deploy@<host>:/srv/home-buddy/gatus/config.yaml
```

Build and start:

```bash
ssh -i ~/.ssh/home_buddy_ci deploy@<host>
cd /srv/home-buddy
docker compose pull bot || true         # ok if it does not exist yet
docker compose build bot                # only if you have not pushed an image yet
docker compose up -d
docker compose ps
docker compose exec bot python scripts/healthcheck.py --http http://127.0.0.1:8080/healthz --db
```

Expected: `PASS http … 200 ok db=True` and `PASS database … 14 tables, alembic 0001`.

## 5. GitHub secrets

Repository → *Settings* → *Secrets and variables* → *Actions*:

| Secret | Value |
| --- | --- |
| `VPS_HOST` | IP or hostname |
| `VPS_USER` | `deploy` |
| `VPS_PORT` | `22` (optional) |
| `VPS_SSH_KEY` | contents of `~/.ssh/home_buddy_ci` (the **private** key) |
| `VPS_HOST_KEY` | output of `ssh-keyscan -p 22 -H <host>` (optional but recommended — pins the host) |

`GITHUB_TOKEN` is enough for GHCR push; no extra PAT is needed in CI.

## 6. Deploying

```bash
git tag v0.1.0
git push origin v0.1.0
```

The `deploy` workflow builds the image, pushes `:<tag>` and `:latest`, copies the compose and Gatus
files, runs `alembic upgrade head` in a one-shot container, restarts the bot, and only then creates
the GitHub release. If the health check fails, the workflow fails — and the previous container is
still running because it is only recreated after the migration succeeds.

Manual deploy of an existing image: *Actions* → **deploy** → *Run workflow* → set `tag` and
`skip_build`.

## 7. Rolling back

1. *Actions* → **deploy** → *Run workflow*.
2. `tag`: the previous release tag (e.g. `v0.0.9`), `skip_build`: **true**.
3. Run. Same migrate → restart → health sequence.

If the migration itself is the problem, restore the database first (next section), then deploy the
older image.

## 8. Restore drill (do this once, for real)

```bash
ssh deploy@<host>
cd /srv/home-buddy
docker compose exec backup restic snapshots --tag postgres --last 3
docker compose exec backup restic restore latest --target /tmp/restore
ls -lh /tmp/restore/backups/

docker compose exec -T postgres createdb -U homebuddy scratch
docker compose exec -T postgres pg_restore -U homebuddy -d scratch --no-owner < /tmp/restore/backups/homebuddy-*.dump
docker compose exec -T postgres psql -U homebuddy -d scratch -c 'select count(*) from transactions;'
docker compose exec -T postgres dropdb -U homebuddy scratch
```

Compare the count with production. Then delete `/tmp/restore` — the box has 10 GB.

Real restore (replace the live database):

```bash
docker compose stop bot
docker compose exec -T postgres dropdb -U homebuddy --force homebuddy
docker compose exec -T postgres createdb -U homebuddy homebuddy
docker compose exec -T postgres pg_restore -U homebuddy -d homebuddy --no-owner < /tmp/restore/backups/homebuddy-*.dump
docker compose start bot
```

## 9. Watching the box

```bash
cd /srv/home-buddy
docker stats --no-stream              # total should stay under ~700 MB
df -h /                               # under 3 GB used
docker compose logs -f --tail=100 bot
docker compose logs --tail=50 gatus
restic snapshots --tag postgres --last 3
```

Gatus alerts the Telegram chat after three consecutive failures and again on recovery, so a single
blip does not page anyone.

## 10. Troubleshooting

| Symptom | Check |
| --- | --- |
| `compose pull` → `denied` | GHCR login on the box expired, or the package is private and the PAT lacks `read:packages` |
| bot container restarts in a loop | `docker compose logs bot` — usually a wrong token or an unreachable `DATABASE_URL` |
| health check fails with 503 | Postgres is down, or migrations did not run (`… upgrade head`) |
| `deploy` fails on `scp` | the `deploy` user cannot write `/srv/home-buddy` (bootstrap sets ownership) |
| disk filling up | `docker system df`, then `docker image prune -af`; the weekly cron should have done it |
| OOM kill | check `dmesg | tail`, `docker stats`; the swap file and `mem_limit`s should prevent it |
| backup sidecar silent | `docker compose logs backup` — usually restic credentials or `RESTIC_PASSWORD` |
| report never arrives | the bot must have been running within the first three days of the month; it catches up only then |
