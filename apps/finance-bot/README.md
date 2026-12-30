# finance-bot

A Telegram bot that records a household's expenses from a **receipt photo** or a **plain
sentence**, then reports the month back as text, a chart and a CSV file.

It is the first app in the [Home Buddy](../../README.md) monorepo. The bot's replies are in
Indonesian (`/laporan`, `/riwayat`, `Simpan`, …); the code, comments and docs are in English.

## What it does

```
you ── photo / text ──▶ Telegram ──▶ finance-bot ──▶ draft ("Simpan / Ubah / Buang")
                                         │                      │ you tap Simpan
                                         ▼                      ▼
                                   AI model (optional)      PostgreSQL ledger
                                                                │
                              /laporan  /export  /stats  ◀──────┘   + monthly report on the 1st
```

- **Nothing is saved without a tap.** The bot shows a draft first. Below the AI's confidence
  threshold there is no one-tap save on purpose.
- **Works without AI.** Without an API key, amounts and dates are read from your own text by
  deterministic rules, and the bot says so. A key adds receipt photos and smarter parsing.
- **Shared household.** One household, several members (owner invites with a 6-digit code).
  Everyone can see and correct entries; corrections are attributed
  ([ADR 0002](../../docs/adr/0002-edit-permissions.md)).
- **Nothing is ever deleted.** `/undo` voids a transaction; the row stays for the audit trail.
- **Monthly report** is sent to the household owner on the 1st at 09:00 (household timezone). A
  restart on the 1st or 2nd still delivers it.

### Commands

| Command | Does |
| --- | --- |
| `/start`, `/help` | create or open the household; command list |
| `/invite`, `/join <code>` | single-use 6-digit code (valid 24 h) / join with one |
| `/laporan [bulan] [kategori]` | overview with a button per category; `/laporan makan` or `/laporan oktober makan` shows one category: total, share, average, change vs last month, top stores/items (names merged ignoring case), biggest entries, budget and a bar chart of the top stores (needs 2+ to compare) |
| `/export [YYYY-MM]` | the month as a CSV document |
| `/riwayat` | latest transactions, each with an **Ubah** (edit) button |
| `/undo` | void your last transaction |
| `/stats` | month-to-date, today, this week, daily average |
| `/anggaran` | monthly budget per category |
| `/akun` | accounts: cash, bank, e-wallet, credit |
| `/kategori`, `/anggota`, `/history` | categories with spend, members, recent corrections |
| `/tagihan [tambah <nama> <nominal> tgl <D> | hapus <nama>]` | recurring bills with 08:00 reminders |
| `/cari <kata> [>500rb] [oktober]` | search by text, amount comparison and month |
| `/belanja [<barang, …> | hapus <nama>]` | shared shopping list; prices now or later; **Selesai** → one transaction |
| `/pengingat [nyala\|mati]` | 20:00 nudge when nothing was recorded today |
| `/tahunan [YYYY]` | year in review + bar chart per month |
| `/hubungkan`, `/lepas` | link / unlink a group to the household (owner, in the group) |

Recording: send a receipt **photo**, a sentence (`makan siang 45rb di sate taichan`), or a whole
day at once (a date line, then one `item amount` per line).

### Groups

Link a group once with `/hubungkan` (owner, inside the group); `/lepas` unlinks it. In a linked
group the bot only reacts to household members, and only to:

- text that starts with **`catat` and contains an amount** — the trigger is stripped before parsing,
  batches work (`catat 26 Oktober` …); `catat` without an amount gets one short hint, an amount
  without `catat` is silence;
- **photos with a `catat` caption** (family photos are never sent to the AI);
- **replies to its own messages** — a saved draft is corrected by replying to its message:
  `salah, 54rb`, `kategori transport`, `kemarin`, `tgl 25`, `di indomaret`, `catatan: untuk arisan` (`catatan -` clears it), `akun bca`, `hapus`. A reply to a
  saved batch asks which line first (`2 50rb`).

Everything else in the group is ignored silently (no onboarding reply, no AI call). Onboarding
(`/start`, `/join`, `/invite`) only works in private chat; in a group it answers with a button to
the private chat. An unlinked group only passes `/hubungkan`; other commands get the hint.

### Scheduled messages (household timezone)

| When | What | Where |
| --- | --- | --- |
| 02:30 every 14 days (on the phone host; cron ticks daily and skips until due) | encrypted backup to Telegram — see `infra/android/` | owner's chat with the bot |
| 1st, 09:00 | monthly report + CSV | linked group, else owner |
| daily, 08:00 | bill reminder H-1 and on the due date, until paid | linked group, else owner |
| Monday, 08:00 (catch-up Tuesday) | weekly summary: change vs last week, top 3 categories, per member, budgets ≥80%, and **⚠️ Lonjakan** when a category is ≥2× its four-week average and ≥Rp 100.000 more (max 3) | linked group, else owner |
| daily, 20:00 | nudge if nothing was recorded that day (`/pengingat mati` turns it off) | linked group, else owner |
| 1 Jan, 09:00 (catch-up to 7 Jan) | year in review + bar chart per month | linked group, else owner |

Every scheduled message claims its key in `report_deliveries` first, so a restart never sends it
twice (`2026-10`, `week:2026-W52`, `nudge:2026-12-29`, `year:2026`, `bill:<id>:<due>:d-1`).

## Run it

**First time, on your own computer** (needs `uv`, `docker`; see the [root README](../../README.md)):

```bash
cp .env.example .env            # then set TELEGRAM_BOT_TOKEN
uv sync --all-packages
moon run compose:up             # PostgreSQL on 127.0.0.1:5433
moon run hb-db:migrate          # create the tables
uv run python -m hb_db.seed     # the default categories (safe to re-run)
moon run finance-bot:dev        # = uv run finance-bot
```

The log should say `polling as @your_bot (…)`. Getting the token and your Telegram id:
[`docs/setup-telegram.md`](../../docs/setup-telegram.md).

**To keep it running 24/7**, pick a host:

| Host | Guide |
| --- | --- |
| A cheap VPS (Docker Compose) | [`docs/deploy-vps.md`](../../docs/deploy-vps.md) |
| An old Android phone (Termux) | [`docs/guide-android-from-scratch.md`](../../docs/guide-android-from-scratch.md) — written for non-technical readers |

> **One bot token, one running copy.** Telegram allows a single long-poller per token. A second
> copy (another terminal, the VPS, the phone) makes both fail with `Conflict: terminated by other
> getUpdates request`.

## Configuration

Everything is read from environment variables or a `.env` file ([`config.py`](src/finance_bot/config.py),
[`.env.example`](../../.env.example)). Never commit a real `.env`.

| Variable | Default | Meaning |
| --- | --- | --- |
| `TELEGRAM_BOT_TOKEN` | *(required)* | from @BotFather; the bot exits at startup without it |
| `TELEGRAM_ADMIN_IDS` | empty | comma-separated Telegram ids allowed to create a household; empty = anyone may `/start` (they still need an invite to join one) |
| `DATABASE_URL` | local dev DB | `postgresql+psycopg://user:pass@host:port/db` |
| `AI_PROVIDERS_FILE` | `packages/hb-ai/providers.toml` | provider registry |
| `DEEPSEEK_API_KEY`, `GEMINI_API_KEY`, `OPENAI_API_KEY`, `OPENROUTER_API_KEY` | empty | one per provider you enable; a provider without a key is skipped  On the Android host, set them with `hb-set-ai-key <provider>`. |
| `AI_BASE_URL_OVERRIDES`, `AI_MODEL_OVERRIDES` | empty | JSON, e.g. point a provider at a local server |
| `DEFAULT_TIMEZONE` / `DEFAULT_CURRENCY` | `Asia/Jakarta` / `IDR` | household defaults |
| `HEALTH_PORT` | `8080` | the health endpoint (loopback only) |
| `QUICKCHART_URL` | `https://quickchart.io/chart` | chart images are rendered by this service |
| `LOG_LEVEL` | `INFO` | |

Built in (in `Settings`): 20 messages / 60 s per user, 5 `/join` attempts per user and 50 globally
per hour (the 6-digit space is small), 20 MB receipt limit (Telegram's own download cap).

## Health endpoint

`GET http://127.0.0.1:${HEALTH_PORT}/healthz` — bound to loopback only.

```json
{"status": "ok", "database": true, "telegram": true, "uptime_seconds": 812.4, "version": "0.1.0"}
```

`200` when the database answers and Telegram connected; `503` (`"status": "degraded"`) otherwise.
`scripts/healthcheck.py --http … --db` wraps it and also verifies the tables and migration level.

## Code map

```
src/finance_bot/
  main.py          startup: DB, bot, scheduler, health server, long polling, network-blip retry
  config.py        Settings
  dispatcher.py    wires routers and middlewares
  middlewares/     DB session per update, member lookup, rate limit, /join attempt limiter
  handlers/        transactions (photo/text/batch), editing, reports, finance, household
  keyboards/       inline keyboards for drafts and edits
  services/        ledger (drafts → transactions), edits/undo, reporting, text parsing, …
  jobs/monthly.py  the 1st-of-month report + restart catch-up
  health.py        /healthz
```

Shared code lives in the packages: `hb-core` (money, dates, categories, the batch parser),
`hb-db` (schema, migrations, repositories — the bot never writes SQL itself), `hb-ai` (provider
registry, capability routing, fallback, prompts).

## Test and lint

```bash
moon run finance-bot:test     # = uv run pytest   (uses a throwaway database, never the dev one)
moon run finance-bot:lint     # ruff + mypy
```

## Failure behaviour worth knowing

- A Telegram network blip at startup is retried with backoff (six attempts) instead of crashing.
- No AI key, or all providers failing: the bot degrades to manual entry and tells you.
- The AI returning prose around JSON, invalid JSON, or an empty reply: one repair turn, then the
  next provider (see `hb-ai/router.py`).
- The same receipt photo twice is caught by its hash and reported, not duplicated.
