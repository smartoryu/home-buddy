# Plan: the bot in a group chat, then bills, a weekly summary, search and a daily nudge

## Context

You added @homebuddy_fina_bot to a family group and sent `/start`. It answered, then ignored every
normal message after that.

**Root cause, confirmed:** Telegram's `getMe` returns **`can_read_all_group_messages: false`**. The
bot has **privacy mode on** (the default for new bots). With privacy on, Telegram delivers only
`/commands`, replies to the bot and @mentions to the bot. A plain `catat makan 45rb` never reaches
it. The log can't show this, because `main.py` sets `aiogram.event` to WARNING and nothing records
updates. `/start` worked only because it is a command.

**Part of the fix is a BotFather setting:** `/setprivacy` → @homebuddy_fina_bot → **Disable**, then
**remove the bot from the group and add it again** (Telegram applies the change only on re-add).

**Turning privacy off without code changes would make things worse,** because the bot was written
for private chats:

| Today | In a group with privacy off |
|---|---|
| `chat_expense` treats any text of 3+ characters as an expense, with an AI call | Every chit-chat line costs an AI call and gets a "nominal not found" reply |
| `receipt_photo` reads every photo | Every family photo is sent to the AI as a "receipt" |
| `MemberMiddleware` replies `ONBOARDING_HINT` to non-members | A guest triggers a reply on every message |
| `/start` by a non-member starts the household setup | A household gets created from a group |

**Already fine:**
- Only the person who made a draft can save or discard it (`services/ledger.py:217`).
- Callbacks from non-members are ignored silently.
- FSM state is per chat and per user.

## Decisions

- **The group holds only household members,** so reports in the group are fine.
- **In a group, the bot reacts only to messages that start with `catat` and contain an amount.**
  - `catat` with no amount → a short hint, because you addressed the bot.
  - An amount with no `catat` → silence.
  - **Private chat is unchanged:** any text with an amount is recorded.
- **Photos in a group:** only with a caption that starts with `catat`. The receipt supplies the amount.
- **The monthly report goes to the linked group**; with no group linked, it goes to the owner as today.
- **Recurring bills:** a reminder the day before and on the due date, with a **Sudah dibayar** button
  that records the bill. The amount can be edited first.
- **Features, in order:** group fix → correct-by-reply → recurring bills → weekly summary (with an
  unusual-spending note) → `/cari` search → daily nudge → shopping list → year-in-review.
- **Voice notes: deferred.** Your gateway has no speech-to-text, and no other provider is available
  right now (see the end of this plan).
- **Times (Asia/Jakarta):** bill reminders 08:00; weekly summary Monday 08:00; daily nudge 20:00;
  year-in-review 1 January 09:00 (alongside the December monthly report).

## Approach

### A. Group support

1. **Link the group:** the owner sends `/hubungkan` in the group. This stores
   `households.group_chat_id` (one group per household, unique). `/lepas` unlinks it.
   - In an **unlinked** group, the bot answers only commands: "Grup ini belum terhubung — pemilik
     rumah ketik /hubungkan". Everything else is silent.
   - If a group is linked to household A, members of other households are ignored there.
2. **`MemberMiddleware`, group-aware.** In a group it checks that the chat is linked and that the
   sender belongs to that household. Non-members, and messages in unlinked groups, are dropped
   silently. Commands in an unlinked group get the hint once.
3. **Trigger filter:** a new `is_group_entry(text)` in `services/text.py` (pure, testable). It
   requires the first word `catat` (case-insensitive) **and** an amount, using the existing
   `_amount_candidates` + `parse_amount`. The `catat` word is stripped before parsing, so a batch
   (`catat 26 Oktober` + lines) still goes through `detect_batch`.
4. **Photos:** `receipt_photo` in a group runs only when the caption starts with `catat`.
5. **Replies in groups thread onto the user's message** (`reply_to_message_id`), so you can tell
   whose draft is whose.
6. **Onboarding stays private.** In a group, `/start`, `/join` and `/invite` answer with a
   deep-link button that opens a private chat with the bot.
7. **Command menu:** add `/hubungkan`, `/lepas`, `/tagihan` and `/cari` to `COMMANDS`, plus
   `set_my_commands` with `BotCommandScopeAllGroupChats` (a shorter menu in groups).

### A2. Correct by replying

- When you **reply** to the bot's "saved" message (or to the `/riwayat` / `/cari` line for that
  transaction), the bot treats your reply as a correction. **Replying to the bot counts as addressing
  it**, so the `catat` rule doesn't apply.
- **Mapping:** a new nullable `drafts.transaction_id`, set when a draft is saved. A reply's
  `(chat_id, reply_to_message.message_id)` looks up the draft, then the transaction. Batches map
  every line of the message; a reply to a batch message asks which line.
- **What a reply can say** (a small deterministic parser in a new `services/corrections.py`):
  - an amount (`54rb`, `salah, 54rb`);
  - `kategori transport` or just a category name;
  - a date (`kemarin`, `tgl 25`);
  - a merchant (`di indomaret`);
  - `hapus` / `batal` (voids the transaction, the same as `/undo`).
  Anything it can't read gets a short hint listing these forms.
- Uses the existing `services/edits.py` (`edit_transaction_field`, `parse_field_value`,
  `notify_author`), so corrections are attributed and logged in `transaction_edits` exactly as
  **Ubah** does today (ADR 0002: any member may correct). The bot replies with the before/after line.

### B. Recurring bills (`/tagihan`)

- **New table `recurring_bills`:** `household_id`, `name`, `amount_minor` (expected), `category_id`,
  `day_of_month` 1–31 (clamped to the month's last day), `active`, `created_by`, `created_at`.
- **Commands:**
  - `/tagihan` lists the bills with their next due date;
  - `/tagihan tambah listrik 450rb tgl 20` adds one (the category is guessed with the existing
    `guess_category`, editable);
  - `/tagihan hapus listrik` removes one.
- **Daily job at 08:00** (household timezone), for every bill due tomorrow or today and not yet
  paid this month:
  - it sends to the group (or to the owner): "💡 Listrik ±Rp 450.000 jatuh tempo besok (20 Des)";
  - buttons: **Sudah dibayar** (records it as a transaction at the expected amount, with the bill's
    category, attributed to the person who tapped) and **Nominal lain** (asks for the amount, then
    records it).
- **"Paid this month"** = a transaction linked to the bill in that month. Add a nullable
  `transactions.recurring_bill_id`, so a paid bill stops reminding.
- **Dedupe** reuses `report_deliveries` with keys like `bill:<id>:<date>:d-1` / `d0`.

### C. Weekly summary (Monday 08:00)

- `WeekPeriod` in `hb_core/time.py` (ISO week, with the same `bounds_utc(tz)` as `MonthPeriod`).
  `category_totals`, `member_totals` and `merchant_totals` then work unchanged.
- The message covers:
  - last week's total, and the change against the week before;
  - the number of transactions;
  - the top 3 categories;
  - each member's share;
  - budgets over 80% this month.
- **Unusual-spending note:** for each category, last week compared with the average of the four
  weeks before it. A category is flagged when it is **at least 2× that average and at least Rp 100.000
  more**, so small categories don't make noise: "⚠️ Makan & Minum minggu ini Rp 1,2jt — 2,4×
  rata-rata 4 minggu terakhir". At most 3 flags; no section when nothing stands out. The data is
  `category_totals` over 5 `WeekPeriod`s, so no new query.
- Sent to the group, or to the owner. Dedupe key `week:2026-W52`; a restart on Monday or Tuesday
  still sends it (the same catch-up idea as the monthly report).

### D. Search (`/cari`)

- `/cari bensin`: text match on merchant, note and category name (`ILIKE`).
- Filters: `>500rb`, `<100rb` (parsed with `parse_amount`), and a month (`oktober`, `2026-10`, using
  `MonthPeriod.parse`).
- Shows the 15 most recent matches with dates and amounts, each with the existing **Ubah** button
  from `/riwayat`, plus the total of the matches.
- New repository function `search_transactions(...)`.

### E. Daily nudge (20:00)

- If nobody in the household recorded anything today: "Belum ada catatan hari ini. Ada
  pengeluaran? Tulis: catat … 🙂".
- Sent to the group, or to the owner. Silent when something was recorded.
- Off switch: `/pengingat mati` / `/pengingat nyala`, stored on the household. Dedupe key `nudge:<date>`.

### F. Shared shopping list (`/belanja`)

A **shopping session** is one trip's list. You can add or remove items at any time, and enter prices
later, while shopping or after.

- **`/belanja telur, susu 2, sabun cuci`** opens a session, or adds to the open one. The household has
  one open session at a time. A quantity in front or behind the item (`2 susu` / `susu 2`) is read.
- **The list message** shows each item with `☐ / ✅` and its price, the running total, and buttons:
  - per item: **✅ Beli**, which asks "Harga telur?" in a threaded reply; the answer is read with
    `parse_amount`, so `30rb` and `2x15rb` work. Also **✖ Hapus**.
  - list: **➕ Tambah**, **🧾 Selesai**, **🗑 Batalkan daftar**.
  - Entering several prices at once also works: reply to the list with `telur 30rb, susu 36rb`.
- **`/belanja`** with no text shows the open list again. **`/belanja hapus susu`** removes an item.
  Anyone in the household can add, remove or price items; each item records who added it.
- **Selesai** (finish):
  - if some items are still unpriced, it asks first: **Lewati yang belum dibeli** or **Isi harganya dulu**;
  - it asks for the store, which is optional (one tap **Lewati**);
  - it then records **one transaction** whose amount is the total, with category Belanja (guessed
    with `guess_category`, editable through the usual **Ubah**) and each bought item as a
    `transaction_items` row with qty, unit price and total;
  - it closes the session and links it to the transaction.
- **Unbought items** can be carried into the next session ("3 barang belum dibeli — pindahkan ke
  daftar berikutnya?").
- **New tables:**
  - `shopping_sessions`: `household_id`, `status` open/closed/cancelled, `opened_by`,
    `opened_at`, `closed_at`, `store`, `transaction_id`, `chat_id`, `message_id`;
  - `shopping_items`: `session_id`, `name`, `qty`, `unit_amount_minor` (nullable),
    `total_amount_minor` (nullable), `bought`, `added_by`, `position`, `removed_at`.
  - A partial unique index enforces one open session per household.

### G. Year-in-review (1 January, 09:00)

- A `YearPeriod` with `bounds_utc(tz)` (same duck type), so the existing totals queries are reused.
- The message covers:
  - the year's total spend and income, and the number of transactions;
  - the top 5 categories and top 5 merchants;
  - the biggest and the quietest month;
  - each member's share;
  - the single largest expense;
  - the change against the previous year, when that year has data;
  - a QuickChart bar chart of spend per month, using the same `chart_url` / `fetch_chart` path as
    the monthly report.
- Sent to the group, or to the owner. Dedupe key `year:2026`; a restart before 7 January still
  sends it. `/tahunan [YYYY]` shows it on demand.

### Database: one migration `0003`

- `households.group_chat_id BIGINT NULL UNIQUE`, `households.daily_nudge BOOL NOT NULL DEFAULT true`
- New table `recurring_bills`; `transactions.recurring_bill_id UUID NULL` (FK, `ON DELETE SET NULL`)
- `drafts.transaction_id UUID NULL` (FK, `ON DELETE SET NULL`) + an index on `(chat_id, message_id)` (correct-by-reply)
- New tables `shopping_sessions`, `shopping_items` (partial unique index: one open session per household)
- Widen `report_deliveries.period` from 7 to 64 characters (one dedupe table for every job)

## Files to modify

- `packages/hb-db/src/hb_db/models.py` and the new `packages/hb-db/migrations/versions/0003_groups_bills.py`
- `packages/hb-db/src/hb_db/repositories/households.py`: `get_by_group_chat`, `link_group`, `unlink_group`
- New `packages/hb-db/src/hb_db/repositories/bills.py`; `transactions.py`: `search_transactions`, plus
  "anything recorded today?" and "bill paid this period?" queries
- `packages/hb-core/src/hb_core/time.py`: `WeekPeriod`
- `apps/finance-bot/src/finance_bot/middlewares/__init__.py`: group-aware membership
- `apps/finance-bot/src/finance_bot/services/text.py`: `is_group_entry`, strip the trigger
- `apps/finance-bot/src/finance_bot/handlers/transactions.py`: group filter and threaded replies; photo caption rule
- `apps/finance-bot/src/finance_bot/handlers/household.py`: `/hubungkan`, `/lepas`, private-only onboarding, `/pengingat`
- New `handlers/bills.py` and `services/bills.py`; new `handlers/search.py`
- New `handlers/corrections.py` + `services/corrections.py` (reply parser); `services/ledger.py` sets `drafts.transaction_id` on save
- New `handlers/shopping.py` + `services/shopping.py`; `packages/hb-db/src/hb_db/repositories/shopping.py`
- `apps/finance-bot/src/finance_bot/jobs/monthly.py` → split into `jobs/` modules: monthly (target =
  group), weekly, bills and nudge, all registered in `build_scheduler`
- `apps/finance-bot/src/finance_bot/main.py`: command menus (private and group scopes)
- Tests under `apps/finance-bot/tests/` and `packages/*/tests/`
- Docs: `docs/setup-telegram.md` (groups section), `docs/guide-android-from-scratch.md` (Part 12),
  `apps/finance-bot/README.md`, `README.md` command table

## Reuse

- `services/text.py`: `_amount_candidates()`, `parse_amount()`, `detect_batch()`, `draft_from_text()`
- `middlewares/__init__.py`: `_command_of()` (already strips `@botname`), `_reply()`
- `hb_db.repositories.households.get_member_by_telegram_id()`
- `hb_db.repositories.transactions`: `category_totals` / `member_totals` / `merchant_totals` (take
  any object with `bounds_utc`), `sum_expenses_between`, `budget_status`, `create_transaction`
- `hb_db.repositories.drafts`: `claim_delivery` / `release_delivery` (dedupe for every job)
- `jobs/monthly.py`: the `send_report` / `catch_up` / `build_scheduler` pattern
- `services/finance.py`: the week maths behind `/stats`; `hb_core.categories.guess_category`
- `handlers/editing.py`: the `/riwayat` **Ubah** keyboard for search results
- Migration style from `packages/hb-db/migrations/versions/0002_batch_drafts.py`
- `services/edits.py`: `edit_transaction_field`, `parse_field_value`, `change_summary`, `notify_author`, `undo_last` (correct-by-reply)
- `hb_db.models.TransactionItem` (shopping-list line items); `hb_core.money.parse_amount` (prices, `2x15rb`)

## Steps

- [x] 1. Migration `0003` + models + repository functions, with tests (CI Postgres)
- [x] 2. `WeekPeriod` + `is_group_entry` (pure functions), with unit tests
- [x] 3. Group-aware `MemberMiddleware`, `/hubungkan` / `/lepas`, private-only onboarding, with tests for every row of the Context table
- [x] 4. Group trigger in `chat_expense` and `receipt_photo`, threaded replies; private chat unchanged, with tests
- [x] 4b. Correct by replying (`drafts.transaction_id`, reply parser, edits via `services/edits.py`), with tests
- [x] 5. Monthly report goes to the linked group when there is one, with tests
- [x] 6. Recurring bills: commands, daily reminder job, **Sudah dibayar** / **Nominal lain**, with tests
- [x] 7. Weekly summary job + unusual-spending note, with tests (flag thresholds, at most 3 flags)
- [x] 8. `/cari`, with tests
- [x] 9. Daily nudge + `/pengingat`, with tests
- [x] 9b. Shopping list: sessions, add/remove, prices later, Selesai → one transaction with items, carry-over, with tests
- [x] 10. Year-in-review job + `/tahunan`, with tests
- [ ] 11. Command menus (private and group scopes); docs and README
- [ ] 12. Commits in batches (one per step), CI green, push, release **v0.3.0**
- [ ] 13. Deploy to the phone: `home-buddy-deploy origin/main` (backup → migrate → restart → health)
- [ ] 14. **You:** BotFather `/setprivacy` → Disable, then remove and re-add the bot in the group, then `/hubungkan`

## Verification

- `uv run pytest` in CI, with handler tests driving fake updates through the real dispatcher:
  - private chat vs group;
  - member vs non-member;
  - linked vs unlinked group;
  - `catat` + amount → draft; amount only → silence; `catat` only → hint;
  - photo without a caption → ignored in groups;
  - jobs: a second run does not resend (dedupe); a paid bill stops reminding.
- On the phone after deploy: `alembic upgrade head` runs inside `home-buddy-deploy`, and
  `healthcheck --db` reports `alembic 0003`.
- In the real group, after the BotFather change:
  - `catat makan siang 45rb` → threaded draft → Simpan;
  - "sudah sampai?" → no reply;
  - `/tagihan tambah tes 10rb tgl <tomorrow>` → reminder at 08:00 → Sudah dibayar records it;
  - `/cari makan` lists the entry;
  - `getMe` shows `can_read_all_group_messages: true`;
  - reply `salah, 50rb` to the saved message → the amount changes, and the edit shows in `/history`;
  - `/belanja telur, susu` → price one item now, add and remove items, price the rest later →
    Selesai → one transaction with line items.

## Not in this plan (ideas still open)

- **Account balances and transfers:** a running *saldo* per account, and `catat transfer 500rb bca ke
  gopay` without counting it as spending.
- **Monthly CSV attached to the 1st-of-month report.**

- **Voice notes (deferred, design agreed):** transcribe first and show the text for confirmation;
  a note counts only when the transcript contains `catat`; in groups, notes over 60 s are skipped
  to cap cost. **Blocked on a speech-to-text model:** the current gateway returns 404 for
  `/audio/transcriptions` and lists no Whisper-type model. Options when you have one: Groq Whisper
  (OpenAI-compatible, `whisper-large-v3-turbo`), OpenAI's transcription API, or whisper.cpp on the
  phone. It would be added as an `audio.transcribe` capability in `hb_ai` and a key through
  `hb-set-ai-key`.

Offered and declined: per-merchant category learning, budget alerts on save, savings goals,
who-paid / settle-up.
