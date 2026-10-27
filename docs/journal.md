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
