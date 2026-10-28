# Home Buddy

A small monorepo of tools for one household. First app: a Telegram bot that records expenses
from a receipt photo or a plain sentence, and reports the month back as text, a chart and a CSV.

```
apps/finance-bot     Telegram bot (Python, aiogram 3)
packages/hb-core     domain models, money, time, categories
packages/hb-db       SQLModel schema, migrations, repositories
packages/hb-ai       OpenAI-compatible providers, capability router, prompts
docker/              compose stacks
infra/               VPS bootstrap, backups, monitoring
docs/                setup guides, ADRs, build journal
```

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
| `/laporan [YYYY-MM]` | monthly report: totals, category shares, members, top merchants, budgets, chart |
| `/export [YYYY-MM]` | the month as a CSV document |
| `/riwayat` | last transactions, each with an **Ubah** button |
| `/undo` | void your last transaction (nothing is deleted) |
| `/stats` | month-to-date, today, this week, average per day |
| `/anggaran` | set / list / clear monthly limits per category |
| `/akun` | list, add and pick accounts (cash, bank, e-wallet, credit) |
| `/kategori`, `/anggota`, `/history` | taxonomy with spend, members, recent corrections |

Send a **photo of a receipt** or a sentence like `makan siang 45rb di sate taichan` to record
something. Nothing is written without a tap.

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
- [`docs/deploy-vps.md`](docs/deploy-vps.md) — deploy the app and the database to a VPS:
  bootstrap, secrets, first deploy, rollback, restore drill.
- [`infra/vps.md`](infra/vps.md) — the box on one page: layout, memory budget, daily commands.
- [`docs/journal.md`](docs/journal.md) — what was built, step by step.
- `docs/adr/` — decisions worth remembering (stack, edit permissions, backups).

## Licence

Private, personal use.
