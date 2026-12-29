# infra/android — run finance-bot on an Android phone

Scripts for hosting the bot on a non-rooted Android phone with Termux. The reasoning, risks and
phase-by-phase setup are in [`docs/plan-android-host.md`](../../docs/plan-android-host.md); this
page is the reference for the files and the day-to-day commands.

## Two worlds

The bot runs inside **proot Debian** (it needs Python ≥ 3.13 and glibc wheels; Termux has neither).
Postgres, runit, cron and the scripts run **natively in Termux**. The checkout lives in proot at
`/opt/home-buddy`; Termux reaches the same files through the rootfs directory
`$PREFIX/var/lib/proot-distro/containers/debian/rootfs/opt/home-buddy`.

| File | Runs in | Installed to | What it does |
|---|---|---|---|
| `harden.sh` | Mac (adb) | — | Disables the phantom-process killer, sets Doze/background exemptions. Re-run after every One UI update. `DRY_RUN=1` previews. |
| `bootstrap.sh` | Termux | — | Installs everything below from the checkout. Re-run after changing anything here. |
| `sv/postgres/run` | Termux | `$PREFIX/var/service/postgres/` | Supervised native Postgres. |
| `sv/crond/run` | Termux | `$PREFIX/var/service/crond/` | Supervised cron. |
| `sv/bot/run`, `sv/bot/log/run` | Termux | `$PREFIX/var/service/bot/` | Waits for Postgres, then runs the bot in proot; logs to `~/logs/bot/`. |
| `sv/sshd/run` | Termux | `$PREFIX/var/service/sshd/` | Overrides the package's run file: waits (60 s max) for the Tailscale address before starting sshd, so it does not restart every second while the VPN is still coming up after a reboot. |
| `in-repo.sh` | proot | stays in the checkout | `cd` to the repo, export `.env`, `exec` the command. Used by the bot, migrations and the health check. |
| `boot/start-services` | Termux | `~/.termux/boot/` | Wake lock + start runit after boot (and the first unlock). |
| `watchdog.sh` | Termux | `~/bin/hb-watchdog` | Cron every 2 min: health check, restart after 3 failures, and a Telegram message for each real problem (bot down/restarted/crashed, hot battery, unplugged, low storage, reboot). |
| `notify.sh` | Termux | `~/bin/hb-notify` | `hb-notify "text"`: message you via the bot (token + id from its `.env`) and/or ntfy. |
| `digest.sh` | Termux | `~/bin/hb-digest` | Cron 08:00: daily summary. Not arriving = the phone is offline. `--print` to preview. |
| `set-ai-key.sh` | Termux | `~/bin/hb-set-ai-key` | Add/replace/remove an AI provider key in the bot's `.env`: `--base-url URL --model NAME` for a third-party OpenAI-compatible gateway (writes `AI_BASE_URL_OVERRIDES` / `AI_MODEL_OVERRIDES`), then checks it with the provider first (a rejected key is never saved), writes atomically (mode 600), restarts the bot and confirms AI is on. No argument = list. |
| `update-termux.sh` | Termux | `~/bin/hb-update-termux` | Safe `pkg upgrade`: alerts paused, backup first (aborts if it fails), services stopped, upgrade, services started and checked, result reported. Leaves sshd running. Log: `~/logs/termux-update.log`. |
| `backup.sh` | Termux | `~/bin/hb-backup` | Scheduled 02:30, but only when 14 days have passed since the last success (`BACKUP_MIN_INTERVAL_HOURS=336`); a manual `hb-backup` always runs. pg_dump → checked → encrypted with `age` to your **public** key → sent to your Telegram chat. Also runs `infra/backup.sh` (restic) if `RESTIC_REPOSITORY` is set. Messages you if it fails; `--keep` leaves the encrypted file. |
| `set-backup-key.sh` | Termux | `~/bin/hb-set-backup-key` | Choose the age public key (refuses a private key, never prints it). |
| `restore.sh` | Termux | `~/bin/hb-restore-drill` | Restore a dump into a throwaway database and compare every table with the live one. Decrypting needs the private key, which is not on the phone. |
| `deploy.sh` | Termux | `~/bin/home-buddy-deploy` | backup → checkout → `uv sync` → migrate → restart → health → rollback on failure. |
| `android.env.example` | — | `~/.config/home-buddy/android.env` | Config for the three commands above (not the bot's `.env`). |

## Daily commands

From the Mac, over Tailscale (`Host hb-phone` in `~/.ssh/config`):

```sh
ssh hb-phone                                  # interactive: sv, hb-backup, home-buddy-deploy all just work
# one-shot commands need a login shell (a bare `ssh hb-phone sv status bot` fails: no SVDIR):
ssh hb-phone 'bash -lc "sv status postgres bot crond sshd"'   # "run" everywhere; bot "down" until cutover
ssh hb-phone 'bash -lc "sv restart bot"'
ssh hb-phone 'bash -lc "hb-update-termux"'                     # upgrade Termux packages safely (not every week)
ssh hb-phone 'bash -lc "hb-backup"'                           # backup now (a file lands in your Telegram chat)
ssh hb-phone 'bash -lc "home-buddy-deploy v0.4.0"'            # ship a tag
ssh hb-phone 'tail -f ~/logs/bot/current'                     # live bot log (no login shell needed)
ssh hb-phone 'tail ~/logs/watchdog.log'                       # only has lines when something was wrong
ssh hb-phone 'bash -lc "hb-notify test; hb-digest --print"'     # try the alerts / preview the summary
ssh -t hb-phone 'bash -lc "hb-set-ai-key deepseek"'           # add/replace an AI key (prompts, hidden)
pbpaste | ssh hb-phone 'bash -lc "hb-set-ai-key deepseek"'  # ...or straight from the Mac clipboard
ssh hb-phone 'touch ~/.cache/home-buddy/maintenance'          # silence alerts while you work
ssh hb-phone 'rm ~/.cache/home-buddy/maintenance'             # ...and turn them back on
```

### Alerts: how they behave

A problem is a *state*: one message when it starts (🔴), a reminder every `REMIND_HOURS` (6) while it lasts, one when it ends (✅). A message that cannot be delivered is retried on the next run (2 min). State lives in `~/.cache/home-buddy/alerts/`; `events.log` there feeds the daily summary. Limits and the optional ntfy topic are in `android.env`.

Every alert originates on the phone, so none can say the phone itself is dead. The 08:00 summary not arriving is the signal for that.


Cron and `deploy.sh` set `SVDIR` themselves; the login-shell wrapper only matters for your own ssh use.

## First-time order

1. Phases 1–2 of the plan: `./infra/android/harden.sh`, Termux packages, Tailscale, sshd.
2. Phase 3: `initdb`, tune `postgresql.conf`, start it by hand once to create the role and database:
   `pg_ctl -D $PREFIX/var/lib/postgresql -l ~/logs/pg-init.log start`, then `pg_ctl ... stop`.
3. Phase 4: proot Debian, clone to `/opt/home-buddy`, `uv sync`, write `.env`, migrate.
4. `sh $PREFIX/var/lib/proot-distro/containers/debian/rootfs/opt/home-buddy/infra/android/bootstrap.sh`
5. Edit `~/.config/home-buddy/android.env`, re-run bootstrap (it only toggles services that are
   now ready), then run the kill tests in plan Phase 5.

## Gotchas

- **`.env` is sourced by bash.** Quote values containing spaces or JSON with single quotes.
- **Never deploy a ref older than the commit that added this directory** — `deploy.sh` needs the
  scripts to exist in the target. It detects that and rolls back.
- **A rollback restores code, not the database.** See the header of `deploy.sh`.
- **proot fails to start on some devices** with a seccomp error: try `export PROOT_NO_SECCOMP=1`
  in `sv/bot/run` and `deploy.sh`.
- **After a reboot nothing starts until the phone is unlocked once** (plan R1).
- **Only one thing may start sshd, crond or postgres at boot.** `bootstrap.sh` warns if another script in `~/.termux/boot/` does; move such scripts aside (they fight the supervisor: after a reboot the hand-started daemon holds the port or pid file and the runit service fails in a loop).
- **Update Termux packages only with `hb-update-termux`**, not `pkg upgrade` directly. A half-upgraded package set took sshd down once (`libcrypto.so.4 not found`), and upgrading under a running Postgres or bot leaves the old binaries loaded.
- **The cron logs trim themselves**: `hb-digest` (08:00) cuts `watchdog.log`, `digest.log` and `backup.log` back to their newest half once they pass `LOG_MAX_KB` (1024).

## Deploy from GitHub

`.github/workflows/deploy.yml` deploys a `v*` tag (or any ref via *Run workflow*) to the phone over Tailscale by running `~/bin/home-buddy-deploy <ref>`; the same workflow publishes the GitHub release. It stays skipped, with a notice in the run summary, until these repository secrets exist (Settings → Environments → `production`):

| Secret | Value |
|---|---|
| `TS_OAUTH_CLIENT_ID`, `TS_OAUTH_SECRET` | a Tailscale OAuth client tagged `tag:ci` (the workflow joins the tailnet as `tag:ci`) |
| `ANDROID_HOST` | the phone's Tailscale address, `100.x.x.x` |
| `ANDROID_USER` | the Termux user (`whoami` in Termux) |
| `ANDROID_PORT` | `8022` |
| `ANDROID_SSH_KEY` | a dedicated deploy private key; add its `.pub` to the phone's `~/.ssh/authorized_keys` |
| `ANDROID_HOST_KEY` | optional, but pins the host: `ssh-keyscan -p 8022 -H <ANDROID_HOST>` |

