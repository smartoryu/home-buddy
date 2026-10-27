# ADR 0002 — Any member may edit any transaction, and everyone is told

- **Status:** accepted (2026-10-27)
- **Affects:** `services/edits.py`, `handlers/editing.py`, `transaction_edits`

## Context

A household shares one wallet but not one memory. The person who notices the mistake — a
misread receipt, a wrong category, yesterday's amount typed as 450.000 — is usually *not* the
person who entered it, and often not the household owner either.

The two obvious designs both fail here:

- **Author-only edits.** The common case (fix my partner's misread receipt while they are at
  work) becomes a message-and-wait loop, and the ledger stays wrong in the meantime.
- **Silent shared edits.** Anyone can rewrite history, and the person whose number changed never
  learns about it. A shared ledger without attribution is worse than a private one.

## Decision

1. **Every member may view and edit every transaction in the household.** There is no ownership
   check on edit, void or category change.
2. **Every change is recorded** in `transaction_edits`: `edited_by`, `original_author_id`,
   `before`/`after` JSONB snapshots, an optional reason and a timestamp. The row is written in the
   same transaction as the change.
3. **The original author is notified** whenever the editor is someone else:
   "Transaksi kamu *Makan siang · Rp 45.000 · 12 Okt* diubah oleh @budi: Rp 45.000 → Rp 54.000".
   The notification is best-effort — a member who blocked the bot must not block the correction,
   so a `TelegramAPIError` is logged and the edit still stands.
4. **Nothing is deleted.** `/undo` and corrections set `status = 'void'`; reports filter on
   `confirmed`, so a month that has already been reported does not silently change its totals.
5. **A member who has written to the ledger cannot be deleted.** Removing them would either
   orphan or cascade their transactions. `/leave` says so instead of guessing.
6. **`/history`** lists recent corrections in the household — the same audit data, readable by
   everyone rather than only by whoever is curious enough to query the database.

## Consequences

- Trust is structural rather than permission-based: the ledger is correctable by whoever is
  closest to the receipt, and nobody can change a number unnoticed.
- `transaction_edits` grows with every correction; it is small (two JSONB snapshots per edit) and
  `edited_by` / `original_author_id` are `ON DELETE SET NULL`, so the audit survives a member
  leaving even though the identity link does not.
- Per-field permissions (e.g. "members may not change amounts") remain possible later: the
  repository already funnels every change through one function, so a policy hook has one place
  to live.
- The button that matters ("Ubah") is on every recent transaction in `/riwayat`, not hidden
  behind an owner-only menu — the design decision is visible in the UI, not just in this file.
