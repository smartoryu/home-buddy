# Home Buddy

A small monorepo of tools for one household. First app: a Telegram bot that records expenses
from a receipt photo or a plain sentence, and reports the month back as text, a chart and a CSV.

It is built to be **cheap to run for years**: a household's traffic is tiny, so it fits on a
1 GB VPS — or on an old Android phone that would otherwise sit in a drawer.

```
apps/finance-bot     Telegram bot (Python, aiogram 3)            → apps/finance-bot/README.md
packages/hb-core     domain models, money, time, categories
packages/hb-db       SQLModel schema, migrations, repositories
packages/hb-ai       OpenAI-compatible providers, capability router, prompts
docker/              compose stacks (development, VPS production)
infra/               VPS bootstrap, backups, monitoring
infra/android/       scripts for hosting the bot on an Android phone (Termux)
docs/                setup guides, ADRs, build journal
```

## Where do I start?

| You want to… | Read |
| --- | --- |
| Understand what the bot does and how it is built | [`apps/finance-bot/README.md`](apps/finance-bot/README.md) |
| Try it on your own computer | [Quickstart](#quickstart) below |
| Run it 24/7 on an **old Android phone**, from zero, no tech background needed | [`docs/guide-android-from-scratch.md`](docs/guide-android-from-scratch.md) |
| Run it 24/7 on a **VPS** | [`docs/deploy-vps.md`](docs/deploy-vps.md) |

## Requirements

| Tool | Version | Why |
| --- | --- | --- |
| uv | 0.8.17 | Python workspace + venv |
| python | 3.14 | pinned in `.python-version` |
| pnpm | 12.9.1 | JS workspace (root tooling, future dashboard) |
| node | 24.19 | pnpm runs on it |
| moon | ≥ 2.5 | one task runner for both worlds |
| docker | any | Postgres, the bot, backups |

`moon setup` installs the pinned ones.

## Commands the bot answers

| Command | What it does |
| --- | --- |
| `/start`, `/help` | create the household, show the command list |
| `/invite`, `/join <code>` | 6-digit single-use invite, or join a household |
| `/laporan [bulan] [kategori]` | monthly report: totals, category shares, members, top merchants, budgets, chart, and a **button per category** for that category's own report (total, share, change vs last month, top stores/items, biggest entries, budget, bar chart). `/laporan makan`, `/laporan oktober makan`, `/laporan 2026-10` |
| `/export [YYYY-MM]` | the month as a CSV document |
| `/riwayat` | last transactions, each with an **Ubah** button |
| `/undo` | void your last transaction (nothing is deleted) |
| `/stats` | month-to-date, today, this week, average per day |
| `/anggaran` | set / list / clear monthly limits per category |
| `/akun` | list, add and pick accounts (cash, bank, e-wallet, credit) |
| `/kategori`, `/anggota`, `/history` | taxonomy with spend, members, recent corrections |
| `/tagihan` | recurring bills: list, `tambah listrik 450rb tgl 20`, `hapus listrik`; 08:00 reminders with **Sudah dibayar** / **Nominal lain** |
| `/cari <kata> [>500rb] [oktober]` | search transactions by text, amount and month |
| `/belanja <barang, …>` | shared shopping list: add / remove items, fill prices now or later, **Selesai** makes one transaction |
| `/pengingat nyala\|mati` | the 20:00 nudge when nothing was recorded that day |
| `/tahunan [YYYY]` | year in review with a chart of spend per month |
| `/hubungkan`, `/lepas` | link or unlink a family **group** (owner, sent inside the group) |

Send a **photo of a receipt** or a sentence like `makan siang 45rb di sate taichan` to record
something. Nothing is written without a tap.

### In a group chat

Link the group once with `/hubungkan` (the owner sends it inside the group; `/lepas` undoes it).
In a group the bot reads only:

- lines that start with **`catat` and contain an amount** — `catat makan siang 45rb`;
- **photos whose caption starts with `catat`** (the receipt supplies the amount);
- **replies to its own message** — correct a saved entry by replying `salah, 54rb`,
  `kategori transport`, `kemarin`, `di indomaret`, `catatan: untuk arisan`, `akun bca` or `hapus`.

Everything else is ignored silently. Reports, bill reminders, the weekly summary and the nudge go
to the linked group; with no group linked they go to the owner privately. Setup commands
(`/start`, `/join`, `/invite`) stay in private chat.

### One message, many expenses

Start with a date, list one expense per line, and each line is saved on that date:

```
26 Oktober
Bubur 16rb
Bensin 200rb
Ramen hakata 159rb
```

The bot replies with the three entries, the total and a single **Simpan semua** button. Lines
starting with `total`/`jumlah` are treated as a summary and skipped; lines with no money in them
are reported as skipped rather than guessed. This works with no AI key — the amounts are read from
your own text, so they cannot be misread by a model.

## Quickstart

```bash
moon setup
pnpm install
uv sync --all-packages

moon run compose:up        # Postgres 17
moon run hb-db:migrate     # schema
moon run finance-bot:dev   # long polling
```

The bot needs `TELEGRAM_BOT_TOKEN` and at least one AI provider key — see `.env.example` and
[`docs/setup-telegram.md`](docs/setup-telegram.md).

## Documentation

- [`docs/setup-telegram.md`](docs/setup-telegram.md) — create the bot, get your ids, invite family.
- [`docs/guide-android-from-scratch.md`](docs/guide-android-from-scratch.md) — the whole journey for
  a non-technical reader: create the bot, prepare an Android phone as the server, get it running.
- [`docs/plan-android-host.md`](docs/plan-android-host.md) — the engineering side of the same:
  why Termux + proot, the risks, the verification notes. Scripts: [`infra/android/`](infra/android/README.md).
- [`docs/deploy-vps.md`](docs/deploy-vps.md) — deploy the app and the database to a VPS:
  bootstrap, secrets, first deploy, rollback, restore drill.
- [`infra/vps.md`](infra/vps.md) — the box on one page: layout, memory budget, daily commands.
- [`docs/journal.md`](docs/journal.md) — what was built, step by step.
- `docs/adr/` — decisions worth remembering (stack, edit permissions, backups).

## Security

- Secrets (`TELEGRAM_BOT_TOKEN`, AI keys, database and backup passwords) live only in `.env` /
  `android.env` on the machine that runs the bot. Both are gitignored; only the `*.example`
  templates are tracked. Never paste a token into an issue or a chat.
- If a token leaks, revoke it in @BotFather (`/mybots` → your bot → *API Token* → *Revoke*) and
  rotate the others.
- The bot uses long polling, so the host needs **no open inbound ports**. The health endpoint binds
  to loopback only.

## Licence

[MIT](LICENSE): use, modify and share freely, keeping the copyright notice. Provided as is,
without warranty.
