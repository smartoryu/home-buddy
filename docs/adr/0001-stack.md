# ADR 0001 — Stack: Python, aiogram, one OpenAI-compatible client, Postgres

- **Status:** accepted (2026-10-27)
- **Affects:** every app in the monorepo

## Context

Home Buddy is a personal/household monorepo. Its first app records expenses from a receipt photo
or a chat sentence and reports the month back. Requirements that drove the choice:

- must run unattended on a 1 vCPU / 1 GB VPS for years;
- the AI part must never be locked to one vendor (Gemini, DeepSeek, OpenAI, OpenRouter, a local
  server were all on the table, and any of them may change capabilities next quarter);
- the ledger cannot contain a wrong number, and every AI-derived number must be reviewable;
- several people in one household share one wallet, with per-person attribution;
- the repo will grow more apps, so the toolchain must not be Python-only.

## Decision

1. **Python 3.14 + aiogram 3**, long polling. Python because the AI/OCR/data tooling and the
   team's familiarity favour it; aiogram because it is the most complete async Telegram framework
   (routers, FSM, middlewares) and its API is stable. Long polling because a personal bot does
   not need a public HTTPS endpoint or certificate renewal.
2. **One OpenAI-compatible client (`openai.AsyncOpenAI` with a `base_url`)**, with capabilities
   declared **per model** in `packages/hb-ai/providers.toml`. The router walks a per-capability
   chain with automatic fallback, one repair retry, and logs every attempt to `extractions`.
   Rationale: DeepSeek's `deepseek-flash` accepts images while `deepseek-v4-pro` is text-only;
   Gemini, OpenAI, OpenRouter and local vLLM all expose the same surface. Hardcoding a vendor
   would have been wrong within weeks. `json_object` + Pydantic validation (not vendor-specific
   JSON-schema modes) is the lowest common denominator that every provider honours.
3. **Postgres 17 in Docker, SQLModel + Alembic.** Postgres because reports are SQL aggregates and
   the household model needs real constraints; SQLModel because the same Pydantic models serve
   the API boundary and the schema; Alembic because autogenerate + review is the cheapest way to
   keep a one-person project's schema honest.
4. **Enums as `VARCHAR`, not native PG types.** Adding a value to a native enum needs
   `ALTER TYPE`, which historically could not run inside a transaction; losing that constraint is
   worth the flexibility for a schema that is still moving.
5. **Money as `BIGINT` minor units plus a currency code.** No floats, no `Decimal` columns, no
   locale-formatted strings in storage. IDR uses whole rupiah.
6. **moon + pnpm + uv, polyglot.** moon is the single task runner (`moon run finance-bot:dev`);
   uv owns the Python workspace (one venv, editable packages); pnpm exists for the JS side and a
   future dashboard. Moon's Python support is still flagged unstable, so every Python task runs
   `uv run …` and does not let moon manage the venv.
7. **Draft-then-confirm write path.** The AI never writes to `transactions`. It writes a
   `drafts` row; a human taps Save. Confidence below 0.75, or items that do not sum to the total,
   opens the draft in edit mode instead of offering a one-tap save.

## Consequences

- Swapping AI vendors is a config change (`providers.toml` + an env key), not a refactor.
- The router is the only place that knows about providers; `hb_ai.extract` and the bot only see
  `ExtractedTransaction`.
- Two runtimes (Python + Node) in one repo: moon hides most of it, but CI installs both.
- SQLModel's mypy story is weak — class attributes are annotated with value types, so column
  expressions confuse the checker. We disable five error codes for `hb_db.repositories.*` only.
- `psycopg` (v3) is the single driver: the same DSN works for the async bot and the sync Alembic
  environment.
