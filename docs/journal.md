# Build journal

Append-only. One entry per meaningful step, committed with that step.

Format: date · step · what changed · what broke · what was decided.

---

## 2026-10-27 · Step 1 · Repository

- `git init -b main` in `home-buddy/`, before any scaffold existed, so the first commit is the
  configured-empty repo and every later step is its own commit.
- Added `.gitignore` (Python, node/pnpm, moon cache, `.env*` except `.env.example`, docker data,
  backups, editor/OS noise), `.editorconfig` (4-space Python, 2-space yaml/json, 100 cols), and a
  `README.md` skeleton with the layout, requirements and quickstart.
- Started this journal. Entries are written in the same commit as the step they describe.
- Notes: `playgrounds/` itself is not a git repo, so `home-buddy/` is standalone and can be
  pushed to its own GitHub remote later.

## 2026-10-27 · Step 2 · Toolchain

- `moon` 2.6.2 + `pnpm` + `uv` workspace: `.moon/toolchains.yml` pins python 3.14, uv 0.8.17,
  node 24.19, pnpm 12.9.1 (the version already on this machine — comicmark pins 11.23, but there
  is no reason to install a second one).
- Root `pyproject.toml` is the uv workspace (`apps/*`, `packages/*`) and holds ruff/mypy/pytest
  config in one place. Packages `hb-core`, `hb-db`, `hb-ai` are `src/`-layout hatchling projects
  with editable installs; `uv sync --all-packages` puts one venv at the root.
- `package.json` scripts wrap the day-to-day commands (`compose:up`, `db:migrate`, `dev`, `test`,
  `lint`, `format`) so a future TS app inherits the same entry points.
- `.env.example` documents every variable the app reads (telegram, database, AI keys per
  provider, timezone/currency, health port, QuickChart).
- Broke: moon rejects `&&` in `command:` (`unsupported_command_syntax`) — switched the compound
  lint tasks to `script:`. Also learned moon runs tasks with the **project** directory as cwd, so
  task paths are relative to the package (`uv run ruff check .`), not the repo root.
- `moon run hb-core:lint` green, `uv run ruff check .` green, `uv run mypy packages` clean.
- Note: mypy warns that the `alembic.*` override is unused until migrations land (step 6).

## 2026-10-27 · Step 3 · Postgres

- `docker/compose.yaml` runs `postgres:17-alpine` with a named volume, `pg_isready` healthcheck,
  and the low-memory tuning from the plan (128 MB `shared_buffers`, 20 connections, 4 MB
  `work_mem`, 384 MB `effective_cache_size`), `mem_limit: 320m`, log rotation 10 MB × 3.
- Host port is **5433**, bound to `127.0.0.1`: another local project already
  owns 5432 on this machine. `.env.example` points `DATABASE_URL` at 5433.
- Production will reuse this file via a `compose.prod.yaml` override that removes the published
  port entirely, so the database is never reachable from outside the compose network.
- `docker compose up -d --wait` → container healthy; `show shared_buffers` = 128MB,
  `max_connections` = 20, `version()` = PostgreSQL 17.11 on Alpine.

## 2026-10-27 · Step 4 · CI, images, changelog

- `.github/workflows/ci.yml`: three jobs — python (ruff lint, ruff format check, mypy, alembic
  upgrade, pytest with coverage against a **Postgres 17 service container**), docker build
  (buildx + gha cache), and gitleaks over full history.
- The image job checks for `docker/Dockerfile` first and skips with a summary note until the
  Dockerfile lands in step 15 — no intentionally red pipeline in the meantime.
- `.github/workflows/changelog.yml` + `cliff.toml`: on every push to `main`, git-cliff rewrites
  `CHANGELOG.md` from conventional commits and commits it back as
  `chore(changelog): update for <sha>`; the job skips that same bot commit to avoid a loop.
- Generated the initial `CHANGELOG.md` locally, so the diff history is visible from day one.
- Broke: `[remote.github]` in `cliff.toml` makes git-cliff fetch commit metadata from
  `api.github.com`, which 404s before the repo exists — removed it (contributor links are not
  worth a hard dependency on a remote).
- Broke: pytest ran zero tests because `testpaths` only listed `apps`/`packages`; added `tests`
  and set `asyncio_default_fixture_loop_scope = "function"` to silence the pytest-asyncio
  deprecation. Added `tests/test_workspace.py` asserting all three packages import at 0.1.0.
- `uv run pytest` → 1 passed; `ruff check .` clean; `mypy packages` clean.

## 2026-10-27 · Step 5 · hb-core

- `hb_core.money`: `parse_amount`/`format_amount`/`split_amount`. Handles `45rb`, `45 k`,
  `Rp 45.000,-`, `1.250.000`, `1,250,000`, `45,5rb`, `2 juta`, `$12.50`; IDR has no minor unit,
  everything else keeps cents. Decimal + ROUND_HALF_UP, never floats
  (`Rp 1.250.000,50` → `1_250_001`, and there is a test saying so).
- `hb_core.time`: `MonthPeriod` (`key`, `label`, `next/previous/shift`, half-open
  `bounds_utc()`), `parse_day_month` with a one-month future tolerance, `parse_datetime`
  (midday default so a receipt is never logged at 00:00), `human_date` in Indonesian.
- `hb_core.categories`: nine expense categories + two income ones, each with slug, Indonesian
  label, emoji and keywords, plus `guess_category()` for the offline fallback. Unknown slugs
  from a model fall back to `lain-lain` instead of raising.
- `hb_core.models`: the extraction contract (`ExtractedTransaction`, `ExtractedItem`,
  `DraftPayload`) with coercions for loose model output (`"Rp 45.000"` → `45000`,
  `"12/10"` → datetime, unknown category → fallback) and `with_confidence_checks()` which
  downgrades confidence when items do not sum to the total (0.45), the date is in the future
  (0.40) or a multi-line receipt has a suspiciously round total (0.60). `needs_review` is the
  gate the confirm UI reads.
- Broke: ruff flagged `timezone.utc` (UP017) and a stray `int(round())` (RUF046) — fixed; 63
  tests pass, ruff and mypy clean.

## 2026-10-27 · Step 6 · hb-db

- `hb_db.models`: 13 tables — households, users, household_invites, accounts, categories,
  transactions, transaction_items, attachments, transaction_edits, drafts, extractions, budgets,
  report_deliveries. Enums are `VARCHAR` (`native_enum=False`, no CHECK) so adding a value later
  is a model change rather than an `ALTER TYPE` in a transaction; money is `BIGINT` minor units;
  every timestamp is `timestamptz` with `server_default=now()`; `categories` uses a
  `NULLS NOT DISTINCT` unique index so a global and a household category cannot collide on slug.
- `0001_init` was autogenerated, then reviewed and committed as a readable revision id (`0001`).
  A second autogenerate afterwards detected **zero drift** (then deleted).
- `hb_db.base`: async engine (`psycopg`), pool of 5, `session_scope()` that commits or rolls back;
  `create_all`/`drop_all` are test-only.
- Repositories: households/members/invites (6-digit `secrets` codes, single-use, 24 h TTL,
  `FOR UPDATE` on redeem, attempt counter), categories (deterministic UUID5 seeds, household
  override wins), transactions (household-scoped reads only, `transaction_edits` with
  before/after JSONB, aggregations for category/member/merchant/summary/budget/CSV), drafts +
  extraction audit, budgets (upsert on the unique key), `claim_delivery` for cron idempotency.
- `python -m hb_db.seed` is idempotent: 11 categories inserted, second run 0; `--demo` adds a
  household with owner + "Tunai" account.
- Broke: `Relationship(lazy=...)` is not a SQLModel parameter (use `sa_relationship_kwargs`);
  `Household | None` and `list[TransactionItem]` annotations under `from __future__ import
  annotations` break SQLModel's relationship parser — removed the future import and the two
  relationships the app does not need. `greenlet` was missing for SQLAlchemy's asyncio layer
  (`sqlalchemy[asyncio]`). pytest-asyncio needs `loop_scope="session"` for a session-scoped
  engine, set via `asyncio_default_*_loop_scope`.
- mypy: SQLModel annotates class attributes with *value* types, so column expressions
  (`Category.household_id.is_(None)`) read as `UUID` calls. Disabled `arg-type`, `union-attr`,
  `attr-defined`, `assignment`, `call-overload` for `hb_db.repositories.*` and `hb_db.seed` only,
  and excluded the generated migration; everything else stays strictly checked.
- 24 repository tests against real Postgres, including the Jakarta month boundary at
  2026-11-01 00:30 (= 31 Oct in UTC) and an idempotent report claim.

## 2026-10-27 · Step 7 · hb-ai

- `providers.toml` declares five providers with **per-model** capabilities and a routing order
  per capability (`vision.receipt`, `text.parse`, `report.summarize`). Keys come from
  `<NAME>_API_KEY`; a provider without a key is skipped, so the file can list more providers than
  you own. `AI_BASE_URL_OVERRIDES` / `AI_MODEL_OVERRIDES` point any of them at a local server.
- `OpenAICompatClient` is ~40 lines around `AsyncOpenAI(base_url=…)` with `max_retries=0` — the
  router owns retries. DeepSeek runs with `thinking: disabled` (its default is on, and extraction
  does not need it).
- `Router`: per-capability chain, **one** repair turn per provider (re-sends the failed answer
  plus the parse/validation error), empty content treated as retryable (documented DeepSeek
  quirk), transport errors fall straight through to the next provider, and `ExtractionFailed`
  carries every `Attempt` for the audit row.
- `extract_receipt` / `extract_text` build versioned prompts from `prompts/*.md`
  (`string.Template`, so the JSON example needs no brace escaping), then run
  `with_confidence_checks()` — a receipt whose items do not add up reaches the bot already below
  the review threshold.
- `Runner` Protocol instead of a concrete `Router` in the extraction signatures, so tests inject
  a stub and never touch the network.
- Tests: 23 for hb-ai — key filtering, vision filtering, override JSON, repair turn, empty
  content, fallback, transport error, fence stripping, prompt substitution, image payload shape,
  and date back-fill. 110 tests total, ruff/format/mypy clean.
- Broke: the router originally asked the registry for a keyed chain, which made injected test
  clients fail `ConfigError`; split `Registry.names_for()` (declared order) from `Registry.chain()`
  (keyed) — presence of a client is the only key check the router needs.
- Also wrote `docs/adr/0001-stack.md` (why Python/aiogram, one compatible client, per-model
  capability, VARCHAR enums, integer money, polyglot toolchain, draft-then-confirm).

## 2026-10-27 · Step 8 · Bot bootstrap + households

- `apps/finance-bot`: `Settings` (pydantic-settings, `.env` aware), `build_bot`, `build_dispatcher`,
  `serve()` with long polling and the command menu, plus `finance-bot` console script.
- Middleware order is explicit in `build_dispatcher`: `DbSessionMiddleware` on
  `update.outer_middleware` (one session per update, commit on success, rollback on error), then
  `MemberMiddleware` + `RateLimitMiddleware` as **inner** middlewares on message and callback
  queries, so aiogram's FSM middleware has already put `state` into `data`. An unregistered user
  is stopped before a handler runs — unless the command is in the onboarding allowlist or an FSM
  state is active (that is how the household-name answer gets through).
- Households: `/start` asks for a name and creates household + owner + "Tunai" account +
  category seeds; `/invite` issues a 6-digit single-use 24 h code (owner only); `/join` works for
  brand-new users (no placeholder household) and for existing members; `/members`, `/leave`
  (with confirm buttons), `/cancel`, `/help`. `AttemptLimiter` caps code guessing at 5/hour per
  user and 50/hour globally.
- Rules that came out of writing the tests: an owner cannot leave a household that already has
  transactions; a member who has written to the ledger cannot be deleted; an owner leaving alone
  deletes the household (the confirm text says so).
- Broke: deleting a user hit three FK walls in a row — `household_invites.used_by`,
  `users.default_account_id` and `transactions.created_by`. Fixed with `ON DELETE SET NULL`
  (invite, default account, edit attribution) and `CASCADE` (transactions of a deleted member,
  attachments of a deleted transaction), then regenerated `0001_init` from a clean schema.
- Broke: two `tests/test_config.py` and two `conftest.py` files make mypy see duplicate modules,
  which aborts the whole check. Excluded `/tests/` from mypy (ruff + pytest still cover them) and
  renamed the bot's file to `test_settings.py`.
- 25 bot tests: name validation, join for new/existing members, single-use and expired codes,
  history guards, membership gate, FSM passthrough, both rate limiters, settings parsing.
  ruff, format and mypy clean.

## 2026-10-27 · Step 9 · Receipt photos

- `services/ledger.py`: `create_draft`, `save_draft` (with category/amount/date/account
  overrides), `discard_draft`, `duplicate_transaction`, `month_total`, and the three renderers
  (`draft_text`, `saved_text`, `duplicate_text`). Saving is guarded: the draft must be pending and
  must belong to the caller, so a stale keyboard cannot double-write.
- Photo handler: largest `PhotoSize`, 20 MB guard, download → sha256 → duplicate check →
  `extract_receipt` → draft → one message that is edited in place (⏳ → draft → saved) so the chat
  does not fill with scaffolding. Category, account and discard are inline; a draft below the
  confidence gate shows **no** one-tap Save.
- Callback data budget was the interesting constraint (64 bytes): draft ids travel as 32-char hex,
  accounts as their index in the stable account list, so `d:acct:<id>:<n>` stays at 42 bytes.
- Attachments are only written on save (a discarded draft should not claim a receipt hash),
  which also makes duplicate detection mean "already in the ledger", not "already seen".
- 17 ledger tests: payload round-trip, save + attachment + items, double-save refused, other
  member's draft refused, category/amount/date/account overrides, discard, duplicate detection
  (including household scoping), month total ignoring voided rows, and the review warning.
- `report:now` is still a placeholder that says so — the real report is step 12.

## 2026-10-27 · Step 10 · Chat expenses

- `services/text.py`: `draft_from_text` prefers the AI router and falls back to
  `fallback_extraction`, which pulls the first plausible amount out of the sentence ("45rb",
  "Rp 45.000", "1,5jt"), guesses the category from keywords and detects income markers
  (gaji/bonus/THR). The fallback always sets confidence 0.45, so it can never one-tap save.
- Handler filter is `F.text & ~F.text.startswith("/")` and the household router is included first,
  so the "nama rumah" answer is consumed by its FSM handler and never reaches the expense parser.
- With no AI at all, the bot still records expenses; it says so in the message instead of failing
  silently. With AI down *and* no number in the text, the reply explains both.
- Same draft renderer and keyboard as photos — one code path, two sources.
- 13 tests: four amount shapes, income detection, no-number cases, AI preferred, AI failure
  falling back, and the two distinct error hints.

## 2026-10-27 · Step 11 · Editing, attribution, undo

- `services/edits.py` + `handlers/editing.py`: draft field edits (amount/date/merchant/category)
  through an FSM, and transaction edits reachable from `/riwayat` — every recent row has an
  "Ubah" button, so the any-member rule is visible rather than theoretical.
- Cross-member edits write `transaction_edits` (before/after JSONB) and message the original
  author: "Catatanmu diubah … diubah oleh @budi: Rp 45.000 → Rp 54.000". A blocked bot is logged,
  never fatal. `/history` lists the household's corrections.
- `/undo` voids your own latest transaction; nothing is deleted, so a reported month keeps its
  totals. Editing your own row does not notify you.
- `apply_draft_field` raises confidence to 0.95 and clears stale line items when a human fixes the
  amount — the item-sum warning is about the model, not about a confirmed number.
- Broke: a date edited on a draft came back as `None`, because the payload round-trips through
  JSONB and `_coerce_datetime` only knew the loose receipt formats. `datetime.fromisoformat` now
  runs first, with a round-trip test in hb-core.
- Broke: merchant text was not whitespace-normalised, and an unknown field said "tidak bisa
  diubah" without "tidak dikenal" — both fixed by the tests.
- Wrote `docs/adr/0002-edit-permissions.md`: why attribution beats permission checks here, why
  nothing is hard-deleted, and why a member with history cannot be removed.
- 20 new tests in this step.

## 2026-10-27 · Step 12 · Report, chart, CSV

- `services/reporting.py`: one `Report` dataclass (summary, previous month, categories, members,
  merchants, budgets) with `delta_minor`/`delta_share`; `render` produces the Markdown-style
  message (totals, delta with ▲/▼, category shares, per-member split, top merchants, budget
  over/under in red/green); `chart_config`/`chart_url` build a QuickChart doughnut (no Chart.js or
  Cairo in the image); `csv_bytes` writes the documented 13 columns with a UTF-8 BOM so Excel on
  Windows opens Indonesian text correctly.
- `/laporan [YYYY-MM]` (alias `/report`) and `/export [YYYY-MM]` resolve the period in the
  household timezone; the report is sent as text first and the chart second, so a failed image
  never hides the numbers. `fetch_chart` returns `None` on HTTP errors or a non-PNG body.
- Merged the old `report:now` placeholder out of the transactions router — the real handler in the
  reports router owns that callback now.
- 15 tests: aggregation, previous-month delta, empty month, budget overrun, chart URL shape,
  three chart-fetch failure modes, CSV header order/BOM/filename, and a two-member export.

## 2026-10-27 · Step 13 · Budgets, accounts, categories, stats

- `/anggaran` (alias `/budget`) lists this month's limits with an ASCII progress bar and red/green
  per row; `/anggaran makan 1,5jt` upserts, `/anggaran hapus makan` removes. Category slugs are
  validated against the taxonomy so a typo is a message, not a silent no-op.
- `/akun` (alias `/accounts`) lists accounts with the default marked, `tambah <nama> <jenis>`,
  `pakai <nama>` and `arsip <nama>`; the last account cannot be archived.
- `/kategori` shows every category **including zeros**, with this month's share and the slug to use
  in `/anggaran` — the list doubles as documentation.
- `/stats` shows month-to-date, per-day average, today, this week, top category and days left;
  income is excluded from "spend" by the SQL (`sum_expenses_between`), not by the renderer.
- Added `sum_expenses_between` to the transaction repository for arbitrary windows.
- 14 tests in this step, all green; ruff/format/mypy clean.

## 2026-10-27 · Step 14 · Monthly scheduler

- `jobs/monthly.py`: an APScheduler cron at **day 1, 09:00** in `Asia/Jakarta` calling
  `run_monthly`, plus `catch_up` on startup for the case where the VPS was off on the 1st
  (only within the first three days).
- Idempotency is a database claim, not a memory flag: `claim_delivery` inserts
  `(household_id, period)` and only the winner sends. A failed send **releases** the claim and is
  committed, so the next run retries instead of silently skipping the month.
- Facts found while testing: the claim and the release must be committed even on failure (my first
  version released and then rolled back, which would have kept the claim — a real double-send
  bug in reverse). `send_report` now returns `SENT | SKIPPED | FAILED` and the caller commits
  whatever happened.
- `reporting.deliver` was extracted so the on-demand `/laporan` and the scheduled report share one
  sender (text → chart → optional CSV, text first so a failed image never hides the numbers).
- Tests: the job tests commit for real (that is the behaviour under test), so they run against a
  truncated schema instead of the rollback fixture — 7 tests covering once-only delivery, claim
  survival across a restart, release-and-retry after a failed send, the catch-up window, two
  households, and a household with no owner.

## 2026-10-27 · Step 15 · Runtime packaging

- `finance_bot/health.py`: an aiohttp endpoint on `127.0.0.1:8080` (`/healthz`, `/`) returning
  `{status, database, uptime_seconds, version}`; 200 when `select 1` works, 503 when it does not.
  Loopback-only on purpose — Gatus reaches it over the compose network, the internet cannot.
- `docker/Dockerfile`: two stages (uv resolves and installs into `/app/.venv`, runtime copies it),
  non-root uid 10001, `HEALTHCHECK` using the endpoint, no uv and no compiler in the final image.
  Built locally: **327 MB**, imports verified inside the container.
- `docker/compose.prod.yaml` (separate from the dev file rather than an override, because a
  published port cannot be *removed* by merge): Postgres with **no ports**, passwords from the
  environment with `:?` so a missing secret fails loudly, `mem_limit` on every service, log
  rotation 10 MB × 3, bot + Gatus + backup sidecar. `docker compose config` validates clean.
- `docker/backup.Dockerfile` + `infra/backup.sh`: Alpine restic client, nightly `pg_dump` custom
  format, upload, `forget --prune` 7 daily / 4 weekly, dump removed on success *and* failure so a
  bad restic config cannot fill the 10 GB disk.
- `infra/gatus/config.yaml`: two checks (bot `/healthz` including the DB, and Postgres TCP) with
  Telegram alerts, failure threshold 3 so a single blip does not wake anyone.
- `scripts/healthcheck.py`: `--http` (bot + DB), `--db` (tables + alembic revision), `--capabilities`
  (per-model `input_modalities` from the provider's `/models`, flagging drift from the TOML), with
  a non-zero exit so a deploy can be gated on it.
- `docs/adr/0003-backup-policy.md`: why nightly logical dumps beat PITR on this box, why receipt
  images are not in the dump, and the restore drill.
- 4 health tests + 4 healthcheck-script tests.

## 2026-10-27 · Step 16 · Infra + deploy pipeline

- `infra/bootstrap.sh`: idempotent provisioning for the box — Docker CE + compose plugin, a
  `deploy` user with the CI key, key-only SSH (`PermitRootLogin prohibit-password`), `ufw` allowing
  only SSH, `unattended-upgrades`, `fail2ban`, **2 GB swap**, `/srv/home-buddy`, and a weekly
  image/builder prune. Nothing that is not the product: no Caddy (long polling needs no inbound
  HTTP), no metrics stack.
- `.github/workflows/deploy.yml`: buildx → GHCR (`:tag` + `:latest`, amd64, gha cache) → **scp the
  compose file and Gatus config** so infra config lives in git → `compose pull` → one-shot
  `alembic upgrade head` container → `up -d bot` → 10× health-check retry → GitHub Release with
  git-cliff notes. `workflow_dispatch` takes a `tag` and `skip_build`, which *is* the rollback
  path; a `deploy-production` concurrency group prevents overlapping deploys.
- `infra/vps.md`: the host layout, the memory/disk budget table, the daily commands and the
  restore drill in one page.
- Broke: Gatus YAML had `"[BODY].uptime_seconds" > 0`, which YAML parses as a folded block scalar
  (`>`), not a comparison — quoted the whole condition. Also removed `storage.path` (invalid for
  `type: memory`). All workflows and compose files now parse with PyYAML.
- Verified: both shell scripts pass `bash -n`, the prod compose validates (`docker compose config`),
  and the deploy workflow's step list renders as intended.

## 2026-10-27 · Step 17 · Operator docs

- `docs/setup-telegram.md`: BotFather walkthrough, token handling, finding your numeric id,
  starting the bot with and without an AI key, the household + `/invite` + `/join` flow, group vs
  DM behaviour (privacy mode, `/cmd@bot`), and a symptom → cause table.
- `docs/deploy-vps.md`: prerequisites, `bootstrap.sh`, every production `.env` value with how to
  generate it, GHCR login, first manual deploy, the exact GitHub secrets, tag-based deploys, the
  rollback path (`skip_build` + previous tag), the **restore drill with real commands**, day-to-day
  monitoring, and a troubleshooting table.
- `infra/vps.md`: host layout, the memory/disk budget table, ports rationale, and daily commands.
- README now lists the bot's commands and points at the two guides, the runbook and the ADRs; the
  pnpm version in the requirements table was corrected to the actual pin (12.9.1).
- All docs were written against commands that exist in `package.json`, `moon.yml` and
  `docker/compose*.yaml`, not invented ones.

## 2026-10-27 · Step 18 · Smoke test and the v0.1.0 tag

- `scripts/smoke.py` + `scripts/smoke.sh`: creates a throwaway database, runs the real migrations,
  then walks the product once — bootstrap a household with two members, record an expense through
  the **fallback** path (no AI key), save it, record a second one as the other member, aggregate,
  render the report, encode the chart URL, export CSV, claim the monthly delivery twice, void a
  row and confirm it leaves the totals. Drops the database at the end.
- Also wired into CI as its own step, so the release checklist is not a document that rots.
- Broke: the first version rewrote the DSN with `str.replace("/homebuddy", …)`, which also hit the
  *user* part of `postgresql://homebuddy…` and connected as `postgres`. Replaced with
  `urlsplit`/`urlunsplit` so only the path changes.
- Result: `all checks passed` — 10/10 smoke checks, **215 tests** (hb-core 63, hb-db 24,
  hb-ai 23, finance-bot 100, root 5), ruff + format + mypy
  clean, both images build.
- Tagged `v0.1.0`. The actual deploy (`git push origin v0.1.0`) needs the repository remote and the
  VPS secrets listed in `docs/deploy-vps.md`; the pipeline itself is verified as far as it can be
  without them (compose config, workflow YAML, image build, health endpoint, smoke run).

## Correction

Earlier entries in this journal quoted running totals for the test suite that I counted by hand
and got wrong. The real numbers, measured at `v0.1.0`:

```
tests/                5
packages/hb-core     63
packages/hb-db       24
packages/hb-ai       23
apps/finance-bot    100
                    ---
                    215
```

## 2026-10-28 · Rule: date-led multi-line messages

- New rule, straight from the user: a message that starts with a date and lists one thing per
  line becomes one transaction per line, all on that date.
- `hb_core.batch`: `parse_dated_batch()` returns `None` unless the shape is exactly "heading +
  at least two entries", so ordinary multi-line chatter still goes down the normal path.
  Headings accept `26 Oktober`, `26 Okt`, `26 Oktober 2026`, `Tanggal 26 Oktober`, `26/10`,
  `26-10-2026`; a missing year uses the "not far in the future" rule already used for receipts.
- `find_amount()` takes the **last unmistakable** amount in a line, where unmistakable means a
  scale suffix, a separator or 4+ digits. That is what makes `2 porsi sate 45rb` → 45.000 and
  `2 porsi` → nothing, instead of two rupiah.
- Merchants lose bullets, numbering, quantities (`2 porsi`) and filler (`di`, `beli`); summary
  lines (`total`, `jumlah`, `subtotal`, `catatan`) are skipped and reported.
- No AI involved on this path: the numbers come from the user's own text, so it cannot hallucinate
  and it works with no key.
- `drafts.batch_id` (migration `0002`) groups the drafts, so the chat gets **one** message with one
  `Simpan semua` / `Buang` decision instead of five keyboards. Saving is per-draft and idempotent —
  a stale button cannot double-write.
- Two side effects worth noting: `guess_category` now matches keywords on **word boundaries**
  (`es teh` → makan, `pesan` → not makan), which made short keywords like `es`/`teh` safe to add;
  and `hb-core` got `bubur`, `ramen`, `soto`, `dimsum`, `jus` and friends so a batch line lands in
  the right category.
- Also fixed while here: a relative `AI_PROVIDERS_FILE` in `.env` now resolves against the repo
  root instead of the current directory (it broke a settings test once a real `.env` existed).
- Tests: 39 for the parser, 12 for the batch flow, plus a smoke stage — 3 rows on 2026-10-26 and
  the month total of 475.000 with the earlier entries.

## 2026-10-28 · Startup resilience

- Live symptom: `TelegramNetworkError … Connection reset by peer` on restart, and the whole task
  died. Diagnosed from this machine: DNS fine (149.154.166.110 / 2001:67c:4e8:f004::9), `curl -4`
  and `-6` both 302, `aiohttp` default and `AF_INET` both 200, and a real `getMe` succeeded
  (`@homebuddy_fina_bot`, id 9055727382). So: a transient reset, not a blocked network.
- The real defect was ours — `serve()` called `getMe()` exactly once and let any network error
  kill the process. Added `_retry_telegram()`: six attempts with exponential backoff, only for
  `TelegramNetworkError` (a bad token raises immediately — retrying cannot fix `Unauthorized`).
  `setMyCommands` gets three attempts and then only warns; polling already retries by itself.
- `/healthz` now reports `telegram: true/false` and returns 503 until `getMe` has succeeded once.
  A bot that cannot reach Telegram is up but useless, and the deploy gate should say so.
- 3 tests for the retry policy (transient → success, exhausted → raise, unauthorized → no retry)
  and 1 for the health flag. 270 tests total.

## 2026-10-28 · Merchant keywords

- Added the brands and Indonesian terms people actually type, per category — coffee chains
  (starbucks, kfc, mcd, mixue, janji jiwa, kopi kenangan, chatime, warteg, bakmi, seblak…),
  transport (maxim, indriver, shell, pertamina, spbu, traveloka…), retail (tokped, tiktok shop,
  blibli, superindo, ikea, mr diy…), bills (telkomsel, indosat, xl, biznet, myrepublic, iuran…),
  health (kimia farma, guardian, watsons, halodoc, vaksin…), entertainment (subscribe, langganan,
  prime, disney, vidio, viu, canva, playstation, cgv, xxi…), home (mesin cuci, kulkas, tukang,
  renovasi…) and education (bimbel, kampus, beasiswa, workshop…).
- Both real misses from the user's own data are covered: **Starbucks → makan** and
  **Subscribe Prime → hiburan**.
- One deliberate tie-break: `air` belongs to tagihan, so `air mineral` was added to makan; with
  equal hits the earlier category wins, which puts mineral water with food.
- Kept short tokens out of the list (`bp`, `tri`, `ace`) where a word-boundary match would still
  be too eager; `xl` and `ac` stayed because they are unambiguous in this context.
- 16 new parametrised keyword cases; 286 tests total.
- Also expired the user's stale pending draft (one row, TTL long past) through
  `expire_drafts`, env-dated exactly as the cron would: 1 expired, 8 saved, 3 discarded.
