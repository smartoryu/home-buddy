# Plan: run finance-bot on the Galaxy A34 as a home "VPS"

## Verdict

**Yes, with one caveat.** finance-bot is a good fit for a phone:

- It uses **long polling**, so it needs no inbound ports, public IP, or domain. Home Wi-Fi behind NAT is fine.
- It needs little: Python ≥3.13, Postgres, about 150 MB RAM, and outbound HTTPS to Telegram and the AI providers.

The caveat: **Docker won't run on this phone.** It isn't rooted (bootloader locked, Knox intact) and Android's kernel has no usable cgroups or namespaces. So `docker/compose.prod.yaml` won't be used as-is. The same pieces (Postgres, bot, watchdog, backup) will run as Termux services.

A second, accepted constraint: after any power blip or reboot the phone needs one physical unlock before anything starts (Android's file-based encryption). That is fine here because the A34 is a **dedicated secondary/testing phone**, not a daily driver.

## What the device has (checked over adb)

| Item | Value | Notes |
|---|---|---|
| Model | Samsung SM-A346E (Galaxy A34 5G), arm64-v8a | |
| OS | Android 16 / One UI 8.5 | the phantom-process killer applies (step 1) |
| RAM | 7.6 GB | far more than the 1 GB VPS |
| Free storage | 24 GB of 106 GB | enough; keep at least 5 GB free |
| Root | none | no Docker; use Termux + proot |
| Role | secondary / testing phone | dedicated to this; the unlock-after-reboot constraint is acceptable |
| Termux | 0.118.3 from F-Droid, plus Termux:Boot and Termux:Widget | correct build (not the Play Store one) |
| Battery | 292 cycles, on charger, about 33 °C | charge limit already set to 90% — keep it there (step 1) |
| Already set | Termux is on the Doze allowlist; stay-awake-on-charge = 3 | |
| Wi-Fi | 10.10.100.6 | use Tailscale, not this LAN IP |

## Target layout

```
Android (no root)
└── Termux (kept alive by wake-lock + foreground notification)
    ├── runit (termux-services), started at boot by Termux:Boot
    │   ├── sv postgres   → native Termux postgresql, 127.0.0.1:5432 only
    │   ├── sv bot        → proot-distro Debian → uv venv (Python 3.14) → `finance-bot`
    │   ├── sv sshd       → openssh on :8022, key-only, reached through Tailscale
    │   └── sv crond      → watchdog (every 2 min), encrypted pg_dump every 14 days → Telegram
    └── Tailscale (Android app), for remote SSH from the Mac
Alerts: hb-watchdog / hb-digest message you through the bot itself (no outside service)
```

**Why this split:**

- **Postgres runs natively in Termux.** It's fast and stable there. Postgres under proot is slow and has shared-memory problems.
- **The bot runs inside proot Debian — this is mandatory, not a preference.** Termux is bionic (Android's libc), and the wheels in `uv.lock` (`pydantic-core`, `psycopg-binary`, `aiohttp`, `jiter`) are glibc `manylinux` builds that cannot load there. Native install would mean compiling the C/Rust extensions on the phone and leaving `uv.lock`. Inside Debian the bot gets those exact wheels plus uv's standalone Python 3.14, which matches `.python-version`. *(An earlier draft also said Termux's Python was too old. That was wrong: Termux now ships 3.14. The glibc point is the real blocker.)*
- **proot shares the host network,** so the bot reaches `127.0.0.1:5432` with no changes. `DATABASE_URL` is the only setting that changes.

## Phases

### Phase 0: decisions (5 min)
1. **Is the VPS bot live right now?** Telegram allows **one** poller per token; a second one gets `409 Conflict`. Choose one:
   - **Migrate**: dump from the VPS, restore on the phone, stop the VPS bot, start the phone bot.
   - **Fresh**: phone only, empty database.
   - **Staging**: create a second bot with @BotFather and test on the phone first. **Recommended.**
2. **Backup target**: an encrypted file in your Telegram chat every two weeks (no account needed); a restic storage service is an optional second copy. Off-device backup is required, because phones get lost, dropped, or factory-reset.
3. **Reboot policy**: see risk R1. One physical unlock after a power blip is acceptable because this is a secondary phone that stays at home.

### Phase 1: harden Android against killing Termux (on the phone + adb, 15 min)

Over adb from the Mac:
```sh
# Turn off the phantom-process killer (Android 12+ kills Termux child processes otherwise)
adb shell settings put global settings_enable_monitor_phantom_procs false
adb shell device_config set_sync_disabled_for_tests persistent
adb shell device_config put activity_manager max_phantom_processes 2147483647
# Exempt from background restrictions
adb shell cmd appops set com.termux RUN_ANY_IN_BACKGROUND allow
adb shell cmd appops set com.termux.boot RUN_ANY_IN_BACKGROUND allow
adb shell dumpsys deviceidle whitelist +com.termux.boot
```

On the phone (Samsung-specific, and all of these matter):
- Settings → Apps → Termux / Termux:Boot → Battery → **Unrestricted**
- Battery → Background usage limits → turn off **Put unused apps to sleep**, and remove Termux from Sleeping or Deep sleeping apps
- Device care → Auto optimization → turn off **Auto restart**
- Battery → **Battery protection**, keep it at **90%** (already configured). The phone stays on the charger 24/7, so a cap is the single most important setting for the battery's life.
- Developer options → **Stay awake** on; lower the screen brightness, use a short screen timeout, and keep it locked
- Software update → turn off **Auto download over Wi-Fi**, and install updates by hand during a maintenance window
- Wi-Fi → advanced → keep Wi-Fi on during sleep; turn off "Switch to mobile data"

**Done when:** `adb shell settings get global settings_enable_monitor_phantom_procs` prints `false`.

### Phase 2: Termux base + remote access (20 min)
In Termux:
```sh
pkg update && pkg upgrade
pkg install openssh termux-services postgresql proot-distro git cronie restic termux-api curl jq
termux-setup-storage            # optional
passwd                          # needed once for sshd; password login gets disabled right after
```
- Install **Termux:API** from F-Droid (for battery and temperature alerts).
- Install the **Tailscale** Android app, sign in, and turn on "Always-on VPN" for Tailscale in Android settings.
- `~/.ssh/authorized_keys` gets your Mac's key. In `$PREFIX/etc/ssh/sshd_config` set `PasswordAuthentication no`.
- `sv-enable sshd`. On the Mac, add `Host hb-phone` (Tailscale IP, Port 8022) to `~/.ssh/config`.
- `termux-wake-lock`, which also goes in the boot script.

**Done when:** `ssh hb-phone uptime` works from the Mac over Tailscale, including on mobile data.

### Phase 3: Postgres (15 min)
```sh
pkg info postgresql                    # record the version — must be >= 17 for a VPS cutover
initdb -D $PREFIX/var/lib/postgresql --data-checksums -E UTF8 --locale=C.UTF-8
# postgresql.conf: listen_addresses='127.0.0.1', port=5432, shared_buffers=256MB,
#                  max_connections=20, timezone='Asia/Jakarta', log_min_duration_statement=500
# Start it by hand for now; Phase 5's bootstrap.sh installs the supervised service.
pg_ctl -D $PREFIX/var/lib/postgresql -l ~/logs/pg-init.log start
createuser -P homebuddy && createdb -O homebuddy homebuddy
```
- **Version check (migration only):** the VPS runs `postgres:17-alpine`; Termux's package was **18.7** on this phone, which is fine — restoring an older dump into a newer server is the supported direction. If it's < 17, do **not** restore a full `pg_dump -Fc` from the VPS; instead run `alembic upgrade head` fresh on the phone and migrate rows with `pg_dump --data-only`, which is far more version-tolerant.
- If migrating and the version matches: on the VPS run `pg_dump -Fc`, `scp` the dump to the phone, then `pg_restore --no-owner -d homebuddy`. Do a dry run first while the VPS stays live.

**Done when:** `psql -h 127.0.0.1 -U homebuddy -c 'select 1'` succeeds. (The "survives `sv restart postgres`" check moves to Phase 5, once runit supervises it. Stop the manual instance with `pg_ctl ... stop` before running bootstrap.)

### Phase 4: bot runtime in proot Debian (30 min, mostly downloads)

**Do the high-risk step first** — if `uv sync` can't resolve on aarch64, you want to know before any other setup:
```sh
proot-distro install debian
proot-distro login debian -- bash -c '
  apt update && apt install -y git ca-certificates curl tzdata
  curl -LsSf https://astral.sh/uv/install.sh | sh
  git clone <repo-url> /opt/home-buddy && cd /opt/home-buddy
  ~/.local/bin/uv python install 3.14
  ~/.local/bin/uv sync --frozen --no-dev --all-packages   # must succeed before continuing
'
```
**Do not pin uv to the Dockerfile's 0.8.17.** `uv python install 3.14` takes the newest 3.14 *that uv version knows about*, and 0.8.17 only knows 3.14.0rc2 — a release candidate that lacks a `typing` internal the locked libraries call (`_eval_type() got an unexpected keyword argument 'prefer_fwd_module'`; found on the device, alembic crashed on import). The pin buys nothing anyway: with `--frozen` uv installs the lockfile as-is and never re-resolves. After `uv sync`, confirm `.venv/bin/python --version` is a final release (the phone got 3.14.11). `--frozen` is safe on aarch64: `uv.lock` already carries `manylinux_2_17_aarch64` / `musllinux_1_2_aarch64` wheels for every native dependency.

- `/opt/home-buddy/.env`: copy the production `.env` and change two things: `DATABASE_URL=postgresql+psycopg://homebuddy:<pw>@127.0.0.1:5432/homebuddy` and `AI_PROVIDERS_FILE=packages/hb-ai/providers.toml`. Then `chmod 600 .env`.
- `uv run alembic -c packages/hb-db/alembic.ini upgrade head`
- Smoke test in the foreground: `uv run finance-bot`, then send `/start` to the bot.

**Done when:** `uv run python scripts/healthcheck.py --http http://127.0.0.1:8080/healthz --db` prints PASS (note: `--db` imports `psycopg`, so it must run in the venv), and a test expense saves end to end, both a text message and a receipt photo.

### Phase 5: supervision + autostart (20 min)

**Two worlds, and each file lives in one of them.** The repo checkout, venv and `.env` are *inside* proot at `/opt/home-buddy`; runit and the native scripts live in *Termux*. Termux can't use the path `/opt/home-buddy`, but it can read the same files through the proot rootfs directory (`$PREFIX/var/lib/proot-distro/containers/debian/rootfs/opt/home-buddy`; older proot-distro used `installed-rootfs/debian` — the scripts auto-detect). `infra/android/` is the canonical, versioned source; `bootstrap.sh` copies the Termux-side files from there into `$PREFIX/var/service`, `~/bin`, and `~/.termux/boot`.

The scripts are written and shellchecked; full reference in [`infra/android/README.md`](../infra/android/README.md). Files under `infra/android/`:

| File | World | Purpose |
|---|---|---|
| `sv/postgres/run` | Termux | `exec postgres -D "$PREFIX/var/lib/postgresql"` (foreground; SIGTERM = clean fast shutdown) |
| `sv/crond/run` | Termux | `exec crond -f -l 0` |
| `sv/bot/run` | Termux | waits for `pg_isready`, then `exec proot-distro login debian --shared-tmp -- /opt/home-buddy/infra/android/in-repo.sh .venv/bin/finance-bot` |
| `sv/bot/log/run` | Termux | `svlogd -tt ~/logs/bot` (rotated logs) |
| `in-repo.sh` | proot | `cd` into the checkout, export `.env` (the AI keys and alembic's `DATABASE_URL` come from `os.environ`, which Docker's `env_file` did on the VPS), `TZ=Asia/Jakarta`, then `exec` the command. Used for the bot, migrations and the health check |
| `boot/start-services` | Termux | goes in `~/.termux/boot/`: `termux-wake-lock; . $PREFIX/etc/profile.d/start-services.sh` |
| `watchdog.sh` | Termux | cron, every 2 min: curl `/healthz`. On 3 failures in a row → `sv restart bot`. Messages you (hb-notify) about each real problem: bot down/restarted/crashed, temp > 45 °C, unplugged, low storage, reboot |
| `backup.sh` | Termux | encrypted Telegram backup (pg_dump → check → age → your chat) and, if configured, the repo's own `infra/backup.sh` (restic, one procedure for VPS and phone); messages you when it fails |
| `restore.sh` | Termux | `hb-restore-drill`: restore a dump into a scratch database and compare with the live one |
| `set-backup-key.sh` | Termux | `hb-set-backup-key`: choose the age public key; refuses a private key |
| `deploy.sh` | Termux | installed as `home-buddy-deploy`: backup → `git checkout <ref>` → `uv sync --frozen` → `alembic upgrade head` → `sv restart bot` → health check (including `--db`). On failure it restores the previous commit; it cannot undo a migration that already ran |
| `harden.sh` | Mac | the Phase-1 adb commands, idempotent, with `DRY_RUN=1` and a verify step; re-run after every One UI update |
| `bootstrap.sh` | Termux | installs the services, boot hook, `hb-watchdog` / `hb-backup` / `home-buddy-deploy` commands, `android.env` and the crontab block from the repo checkout; holds back `postgres` and `bot` (a `down` file) until the cluster and `.env` exist |
| `android.env.example` | Termux | config for watchdog/backup/deploy (Postgres credentials, restic, alert limits, optional ntfy topic) — not the bot's `.env` |
| `README.md` | — | runbook and daily commands |

`sshd` has no file here: `termux-services` already ships it.

- Run `bootstrap.sh` (it installs the crontab block: watchdog every 2 min, backup check at 02:30 Asia/Jakarta (runs when 14 days due), and enables `crond`, `postgres` and `bot` once their prerequisites exist). Fill in `~/.config/home-buddy/android.env`, then re-run it.
- Add the extra Phase-3 check here: `sv restart postgres` and confirm `psql` still connects.

**Signal propagation through proot — verified broken, now fixed.** runit stops a service with SIGTERM, and proot does **not** forward it to the program it runs. On the phone, `sv restart bot` timed out (`got TERM`) while the old bot kept polling: new settings never applied, and a restart could leave two pollers on one token (Telegram `409 Conflict`). `sv/bot/run` therefore runs proot in the background, traps TERM itself, and signals the bot directly — SIGINT (a clean shutdown in `main.py`), then SIGTERM, then SIGKILL. After the fix: `sv restart bot` returns at once, exactly one bot process exists afterwards, and `kill -9` on the bot is recovered by runit within seconds, with no `Conflict` in the log.

**Done when (kill tests):**
1. Kill the bot (`kill -9 <pid>`) → the bot is back within about 5 s. *(Passed on the phone.)*
2. `sv restart bot` → the old PID is actually gone, the new one answers, and Telegram does not report a conflict. *(Passed on the phone after the fix above.)*
3. Swipe Termux away from recents → the bot is still answering.
4. Leave the screen off overnight → the bot still answers in the morning and the 08:00 summary arrived.
5. Reboot the phone and unlock it once → everything is back with no manual steps.

### Phase 6: alerts, monitoring + backups (20 min)

**Alerts (built, tested on the phone).** `hb-notify` messages you through the bot you already run (token and id read from its own `.env`; sending needs no polling, so it cannot conflict with the running bot), with an optional ntfy channel. `hb-watchdog` turns problems into *states*: one message on start, a reminder every `REMIND_HOURS`, one on resolution, retry when delivery fails, and a `maintenance` file to silence it. It covers a restarted or stopped bot, a crash runit recovered (detected by the bot's **start time**, so a crash loop is caught too), a hot battery (with hysteresis), unplugging, low storage and a phone reboot. `hb-digest` sends a summary at 08:00. 26 tests cover the timing (`tests/test_android_alerts.py`), and each message type was triggered on the real phone.

**The limit of free, on-phone alerting.** Every alert comes *from the phone*, so none can report that the phone is dead or offline. The free substitute is the 08:00 digest: not arriving by about 08:30 means go and look. Outside services (Healthchecks.io, Grafana Cloud) were considered and **dropped**: the digest is the accepted signal for a dead phone.

**Metrics / dashboards: none.** The daily digest carries the numbers that matter (uptime, restarts, transactions, DB size, battery, storage).

**Backups (built and tested on the phone; the real key is yours to set).** Backblaze B2 was the first idea, but a dump is ~40 KB, so a storage service is more machinery than the job needs. Free alternatives were compared (Cloudflare R2 10 GB, Google Drive 15 GB via rclone, Koofr 10 GB, Oracle Always Free; Storj is a 30-day trial and IDrive e2 is paid) and the chosen default needs none of them:

- `hb-backup` (02:30; scheduled runs only when 14 days have passed since the last success): `pg_dump` → checked with `pg_restore --list` → encrypted with **age** to a *public* key → sent to your Telegram chat as a document, silently, with its sha256 in the caption. The phone only ever holds the public key (`hb-set-backup-key` refuses a pasted private key), so a stolen phone or a reader of the chat cannot open a backup; only the private key, kept off the phone, can. Several recipients are allowed so a spare key works. It refuses anything over 45 MB (Telegram's bot limit is 50 MB) and tells you to use restic instead.
- The restic destination (`RESTIC_REPOSITORY`, any S3-compatible service) remains as an optional, independent second copy; both can run together.
- With neither configured it does nothing, because an unencrypted dump lying on the phone is not a backup. A success is recorded; the watchdog alerts when none has succeeded for 36 h (which also catches cron not running) and the 08:00 summary shows the last backup's age.
- `hb-restore-drill` restores a dump into a throwaway database and compares every table with the live one. Differences from rows added after the backup are shown, not failed; a missing table or a failed restore is.
- Verified on the phone with a throwaway key pair: the uploaded file carries the age header and contains neither the dump magic nor a table name; a second key fails to open it; the right key restores all 14 tables with matching counts; the scratch database is dropped. Limits: Telegram stores the files but gives no retention control, and losing the private key makes every backup unreadable.

**Done when:** the restore drill passes (it did, with a throwaway key; repeat it with your real key and a real downloaded backup). Alerts were verified by forcing each condition (hot battery, unplugged charger, bot stopped, bot killed) and receiving the message.

### Phase 7: deploy flow + cutover
- **Deploy from the Mac:** `ssh hb-phone home-buddy-deploy v0.x.y` (installed by `bootstrap.sh`; takes a tag, sha, or `origin/<branch>`). Re-run `bootstrap.sh` after a deploy that changes anything under `infra/android/`.
- **Built:** `.github/workflows/deploy.yml` is now `deploy-android`: a `v*` tag (or a manual ref) joins the tailnet with `tailscale/github-action`, SSHes to the phone's Tailscale address and runs `~/bin/home-buddy-deploy <ref>`. It is skipped with a notice until the `TS_OAUTH_*`, `ANDROID_*` secrets exist (listed in `infra/android/README.md`), and a tag push still publishes the GitHub release. The old docker-compose/VPS deploy and GHCR image push are gone; `docker/compose.prod.yaml` remains for a VPS.
- **Cutover (if migrating):** stop the VPS bot → final `pg_dump` → restore on the phone → `sv up bot` → smoke test → leave the VPS stopped but intact for 1–2 weeks as a fallback, then decommission it.
- Add an ADR 0004 recording why the host moved and what was traded off: availability, no Docker, physical risk.

## Risks and mitigations

| # | Risk | Impact | Mitigation |
|---|---|---|---|
| R1 | **After any reboot, Android delivers BOOT_COMPLETED only after the first unlock** (file-based encryption). Termux:Boot waits until you unlock. | Bot down until someone unlocks the phone | Turn off auto-restart and auto-updates (Phase 1). A "phone restarted" message arrives once it is back; a missing 08:00 summary means it is not. Optionally a UPS or power bank on the charger. Removing the lock screen is possible but not recommended for a phone that holds secrets. |
| R2 | One UI updates reset the phantom-process or battery settings | Silent kills | Keep the Phase 1 adb commands in `infra/android/harden.sh` and re-run after every OS update. Upgrade Termux packages only with `hb-update-termux` (pauses alerts, backs up, stops services, upgrades, restarts, checks), never `pkg upgrade` under a running server. The watchdog's alerts and the 08:00 summary catch it. |
| R3 | Battery swelling from 24/7 charging | Fire or hardware risk | 90% charge limit (already set), temperature alert, keep it out of direct sun and not under pillows, inspect it monthly. 292 cycles is fine for now. |
| R4 | Home internet or power outage | Downtime | Long polling resumes on its own (startup network retry was added in 53ba46a). Telegram retains unconfirmed updates ~24 h, so a short outage loses no expense messages. No alert can leave the phone while it is offline; the missing 08:00 summary is the signal. Acceptable for a household bot. |
| R5 | Phone lost, stolen, or broken | Data loss | Nightly encrypted backup to your Telegram chat (and optionally a storage service), a restore drill, and a stale-backup alert. RPO 24 h, same as ADR 0003. The private key must be stored safely off the phone. |
| R6 | Two bots polling one token | `409 Conflict`, missed updates | Phase 0 decision. Never start the phone bot while the VPS bot runs, except with a staging token. |
| R7 | proot overhead | Somewhat slower Python | Not significant: the work is I/O-bound (Telegram/AI HTTP). Postgres runs natively. |
| R8 | Secrets on the phone | `.env` exposure | `chmod 600`, encrypted phone storage (default), sshd key-only, access only over Tailscale. Bind sshd to the Tailscale IP only (`ListenAddress 100.x.x.x`), otherwise it listens on `0.0.0.0:8022` and is reachable from the whole LAN. |

## Estimated effort
About 4–6 hours of hands-on work (proot + uv + Samsung settings + the runit-in-proot signal check + a real restore drill), plus an overnight soak before cutover. Repo changes: `infra/android/*`, one ADR, and optionally a deploy workflow job. No application code changes are needed.

## Appendix: why this is safe, verified against the repo and the device
- **aarch64 wheels are in the lock.** `uv.lock` carries `manylinux_2_17_aarch64` / `musllinux_1_2_aarch64` wheels for `psycopg-binary`, `pydantic-core`, `aiohttp`, `greenlet`, and `jiter` — `uv sync --frozen` resolves without compiling.
- **alembic is a runtime dependency** (in `packages/hb-db/pyproject.toml`), so `--no-dev` keeps it and the migration step works — same as the current deploy flow.
- **`device_config` is writable on this phone** (confirmed over adb: `device_config list activity_manager` returns clean, `max_phantom_processes` is currently unset), so the Phase-1 hardening applies. It is firmware-dependent and must be re-run after One UI updates.
- **`healthcheck.py --db` imports `psycopg`** and must run inside the venv; the native watchdog only curls `/healthz`, so the two are consistent.
- **proot shares the host network namespace**, so the bot in proot reaches native Postgres at `127.0.0.1:5432` and the Termux-side watchdog reaches the bot's `127.0.0.1:8080` with no port mapping.
- **Script behavior was tested on the Mac** with a mock health server and a stub `sv` (initial version; alerting later got its own test suite, `tests/test_android_alerts.py`): 3 consecutive 503s → `sv restart bot`; recovery → counter reset; `in-repo.sh` → `.env` exported, missing `.env` is a hard error. All scripts pass `shellcheck`. **Not yet tested on the phone itself** — that is what the Phase 4–5 "done when" checks are for.
