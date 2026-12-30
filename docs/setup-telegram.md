# Setting up the Telegram bot

Everything below is done once. It takes about ten minutes and needs no coding.

## 1. Create the bot

1. Open Telegram and talk to [@BotFather](https://t.me/BotFather).
2. Send `/newbot`.
3. Give it a display name — e.g. `Home Buddy` — then a username that ends in `bot`, e.g.
   `homebuddy_ayu_bot`. The username must be unique across Telegram.
4. BotFather replies with a token that looks like `8123456789:AAH...`. **Treat it like a
   password**: anyone with it controls your bot.

If you lose the token, `/mybots` → your bot → *API Token* → *Revoke current token*.

## 2. Put the token on the machine that runs the bot

In the repo, on your laptop:

```bash
cp .env.example .env
# edit .env:
#   TELEGRAM_BOT_TOKEN=8123456789:AAH...
```

The bot refuses to start without it (`TELEGRAM_BOT_TOKEN is empty — see docs/setup-telegram.md`).
`.env` is gitignored; never commit it and never paste the token into an issue.

## 3. Know your own Telegram id

The bot identifies you by a numeric id, not by your username (usernames change).

1. Send anything to [@userinfobot](https://t.me/userinfobot); it replies with your `id`.
2. Optionally put it in `.env` as `TELEGRAM_ADMIN_IDS=123456789` — with it set, only those ids may
   create a household.

## 4. Start it

```bash
moon setup
pnpm install
uv sync --all-packages
moon run compose:up        # Postgres 17 on 127.0.0.1:5433
moon run hb-db:migrate     # schema
uv run python -m hb_db.seed   # categories (safe to re-run)
moon run finance-bot:dev
```

The log should show `polling as @your_bot (123456789)`.

No AI key yet? That is fine — the bot still records expenses from text, using the deterministic
fallback, and tells you it did. Add a key when you want receipt photos and better parsing:

```bash
DEEPSEEK_API_KEY=...   # or GEMINI_API_KEY=, OPENAI_API_KEY=, OPENROUTER_API_KEY=
```

## 5. Create the household

In Telegram, open your bot and send `/start`:

1. It asks for a household name — e.g. `Rumah Ayu`.
2. It creates the household, makes you the **owner**, creates a `Tunai` account and seeds the
   categories.
3. `/invite` returns a **6-digit code**, valid 24 hours and single-use.
4. Your partner sends `/join 482913` to the same bot. If they had their own household with no
   transactions, it is cleaned up automatically; if it already has history, the bot refuses and
   says why.

`/members` lists everyone, with roles. `Semua anggota bisa melihat dan mengoreksi catatan rumah
ini` — that is a deliberate design choice, see `docs/adr/0002-edit-permissions.md`.

## 6. Recording something

- **Photo**: send a receipt as a photo (not as a file) — the bot reads amount, date, merchant,
  line items and category, then shows a draft with **Simpan / Ubah / Kategori / Buang**. Below the
  confidence threshold there is no one-tap save on purpose.
- **Text**: `makan siang 45rb di sate taichan`, `bensin 100.000`, `gajian 8jt`.
- **A whole day at once** — start with a date, one expense per line:

  ```
  26 Oktober
  Bubur 16rb
  Bensin 200rb
  Ramen hakata 159rb
  ```

  All three are saved on 26 October after one **Simpan semua** tap. `26 Okt`, `26/10`,
  `26-10-2026` and `Tanggal 26 Oktober` all work as the heading. A line starting with `total` or
  `jumlah` is ignored, and lines without an amount are listed as skipped instead of guessed.
- The same photo twice is caught by its hash and reported instead of duplicated.

## 7. Groups vs direct messages

- **Direct message** is the normal setup: one chat per person, one shared household. Everything
  works there with no extra steps.
- **A family group** works too, and is where the scheduled messages go once it is linked.

### Making the bot work in a group

1. In **@BotFather**: `/setprivacy` → choose your bot → **Disable**. (New bots start with privacy
   *on*, which means Telegram does not deliver ordinary group messages to the bot at all.)
2. **Remove the bot from the group and add it again** — Telegram only applies the change on re-join.
3. In the group, the **owner** sends `/hubungkan`. The bot confirms the group is linked to the
   household. `/lepas` unlinks it again.

Now in the group:

- **Record** with the trigger word `catat` **and** an amount: `catat makan siang 45rb`. The trigger
  is removed before parsing, so batches work too (`catat 26 Oktober` + lines). `catat` without an
  amount gets a short hint; an amount without `catat` is treated as chit-chat and ignored.
- **Photos** are read only when the caption starts with `catat` (`catat struk ini`) — family photos
  are never sent to the AI. The receipt supplies the amount.
- **Correct** a saved entry by **replying to the bot's message**: `salah, 54rb`,
  `kategori transport`, `kemarin`, `tgl 25`, `di indomaret`, `catatan: untuk arisan`, `akun bca` or `hapus`. (Replying to the bot counts
  as addressing it; no `catat` needed.) Replying to a saved batch asks which line first: `2 50rb`.
- **Only household members** are answered; anyone else in the group is ignored silently, and an
  unlinked group only responds to `/hubungkan`.
- Setup commands (`/start`, `/join`, `/invite`) stay in private chat — in a group they answer with a
  button to the private chat.
- Commands in groups can be `/laporan@your_bot`; Telegram offers them in the menu automatically.
- The **monthly report**, **bill reminders**, the **weekly summary** and the **daily nudge** go to
  the linked group; with no group linked they go to the owner privately.
- If the group has only your household in it, that is the intended setup. People outside the
  household would see the group's reports but never be able to record or edit.

Do not run two copies of the bot against the same token. Telegram allows one long poller; the
second one gets `Conflict: terminated by other getUpdates request`.

## 8. When something is wrong

| Symptom | Likely cause |
| --- | --- |
| `Unauthorized` on startup | token is wrong or was revoked — copy it again from BotFather |
| Bot answers nothing, log shows `Conflict` | a second poller is running (another terminal, a container, the VPS) |
| Bot silent in a group | privacy mode is on, or it was not added to the group |
| `Aku belum kenal kamu` for everything | the account is not a member yet: `/start` or `/join <code>` |
| `Aku belum punya akses ke model AI` | no `*_API_KEY` in `.env`, or the key's provider is not in `packages/hb-ai/providers.toml` |
| `Fotonya terlalu besar` | Telegram's bot download limit is 20 MB — send it as a photo, not a file |
| `/invite` says only the owner can invite | you joined with a code; ask the owner to invite |
| Codes rejected as expired | 24 h TTL — generate a new one with `/invite` |

Logs are the fastest path: `moon run compose:logs` for the database and the bot's own stdout for
the rest.
