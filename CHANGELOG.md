# Changelog

All notable changes to Home Buddy. Generated from conventional commits by
[git-cliff](https://git-cliff.org) — do not edit by hand.

## [unreleased]

### Bug fixes
- **test:** Never point the test fixtures at the dev database
- **finance-bot:** Survive a Telegram network blip at startup
- **scripts:** Query alembic's real version column in healthcheck --db
- **infra:** Find the proot-distro rootfs on current releases
- **infra:** Keep the bot service down while the Telegram token is empty
- **infra:** Never let the watchdog start a bot that was stopped on purpose
- **infra:** Pick the attached Android device instead of hardcoding a serial
- **infra:** Stop the bot properly, because proot swallows SIGTERM
- **infra:** Detect a bot restart by its start time, not by its uptime
- **infra:** Stay quiet on the watchdog's first run
- **test:** Do not let the settings defaults test inherit DATABASE_URL
- **infra:** Treat Gemini's 400 for a bad key as a rejected key
- **infra:** Keep PostgreSQL notices out of the restore drill's output
- **infra:** Do not report a boot-time bot restart as a crash
- **infra:** Warn about extra boot scripts that fight the supervisor
- **infra:** Make sshd wait for the Tailscale address after a reboot
- **infra:** Match the health payload the bot really sends in hb-update-termux
- **test:** Compare the health version with the package version, not a literal


### Chores
- **repo:** Initialise the home-buddy monorepo
- **toolchain:** Wire moon, pnpm and the uv workspace
- **db:** Add the postgres 17 compose stack
- **docker:** Default the bot image to the smartoryu registry namespace
- Ignore per-phone config, dumps and bundles
- Ignore backup files and age keys left in the working tree


### Documentation
- Setup guide and vps runbook
- **journal:** Correct the test counts
- **infra:** Add runbook for the Android host
- Add plan for hosting finance-bot on an Android phone
- **plan:** Correct claims that did not survive contact with the phone
- **infra:** Note that non-interactive ssh needs SVDIR and ~/bin on PATH
- **infra:** One-shot ssh commands need a login shell on Termux
- **finance-bot:** Add README for the app
- Refresh the root README for a public repo
- Add a beginner's guide to running the bot on an Android phone
- Record the proot signal finding and the kill-test results from the phone
- Describe the built-in alerts and the daily summary
- Drop Healthchecks.io and Grafana Cloud from the plan
- Use hb-set-ai-key instead of editing .env by hand
- Describe the encrypted Telegram backup and how to restore it
- Record the new update routine, log trimming and CI deploy


### Features
- **hb-core:** Money, time and the extraction contract
- **hb-db:** Schema, migration, repositories and seeds
- **hb-ai:** Capability router over any OpenAI-compatible provider
- **finance-bot:** Bootstrap the bot and household onboarding
- **finance-bot:** Read receipt photos into drafts
- **finance-bot:** Turn a sentence into a draft
- **finance-bot:** Let any member correct anything, with attribution
- **finance-bot:** Monthly report, chart and CSV export
- **finance-bot:** Budgets, accounts, categories and quick stats
- **finance-bot:** Send the monthly report exactly once
- **finance-bot:** Save a date-led message as one transaction per line
- **hb-core:** Recognise the merchants people actually type
- **infra:** Add adb script to keep Termux alive on Android
- **infra:** Add runit services for running the bot on Android
- **infra:** Add watchdog and backup for the Android host
- **infra:** Add deploy script for the Android host
- **infra:** Add bootstrap that installs the Termux side from the checkout
- **infra:** Make ssh sessions usable and keep sshd across reboots
- **infra:** Add hb-notify to message you through the bot or ntfy
- **infra:** Alert on real problems from the watchdog
- **infra:** Add a daily summary message
- **infra:** Add hb-set-ai-key to manage the bot's AI provider keys
- **infra:** Let hb-notify send a file
- **infra:** Back up to Telegram, encrypted with a public key only
- **infra:** Add hb-restore-drill to prove a backup restores
- **infra:** Alert when backups stop, and show their age in the summary
- **infra:** Add hb-set-backup-key to choose the backup's public key
- **infra:** Add hb-update-termux, the safe way to upgrade Termux packages
- **infra:** Trim the cron logs from the daily summary
- **infra:** Let hb-set-ai-key use a third-party gateway's base URL and model


### Infrastructure
- Add lint, type, test, image and secret workflows
- Package the bot for a 1 GB box
- **infra:** Provision the vps and deploy on a tag
- Scan the whole git history for secrets, not just the newest commit
- **deploy:** Deploy the Android phone over Tailscale instead of the VPS


### Refactoring
- **infra:** Drop the Healthchecks.io pings


### Testing
- End-to-end smoke test against a throwaway database
- **finance-bot:** Prove the text handler wires the batch path
- **infra:** Cover when the alerting scripts send a message
- **infra:** Cover hb-set-ai-key against a mock provider
- **infra:** Use obviously fake keys so gitleaks stops flagging the fixtures
- **infra:** Cover the encrypted backup, the restore drill and backup staleness



