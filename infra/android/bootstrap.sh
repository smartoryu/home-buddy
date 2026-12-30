#!/data/data/com.termux/files/usr/bin/sh
# Install the Termux-side half of the setup from the repo checkout. Run in TERMUX, after the
# repo is cloned inside proot (plan Phase 4):
#
#   sh $PREFIX/var/lib/proot-distro/containers/debian/rootfs/opt/home-buddy/infra/android/bootstrap.sh
#
# Termux cannot see `/opt/home-buddy`, but it can see the proot rootfs as a normal directory
# (path auto-detected below), so
# the checkout is the single source of truth and this script copies from it. Safe to re-run
# (after every deploy that touches infra/android/): files are overwritten, android.env is not.
#
# What it installs:
#   runit services  postgres, crond, bot, sshd  → $PREFIX/var/service/   (sshd's run file waits for Tailscale)
#   boot hook                                    → ~/.termux/boot/start-services
#   commands        hb-watchdog hb-notify hb-digest hb-set-ai-key hb-set-backup-key hb-backup
#                   hb-restore-drill hb-update-termux home-buddy-deploy → ~/bin/
#   crontab         watchdog every 2 min, backup check 02:30 daily (runs when 14 days due), summary 08:00 daily
#   shell           SVDIR + ~/bin on PATH for ssh and login shells (~/.bashrc, ~/.profile)
#   config          android.env (first run only)  → ~/.config/home-buddy/ (chmod 600)

set -eu

PREFIX="${PREFIX:-/data/data/com.termux/files/usr}"
HOME_DIR="${HOME:-/data/data/com.termux/files/home}"
# proot-distro 5.x keeps containers under containers/<name>/rootfs; older releases used
# installed-rootfs/<name>. Pick whichever exists unless HB_ROOTFS is set.
if [ -z "${HB_ROOTFS:-}" ]; then
    for dir in "$PREFIX/var/lib/proot-distro/containers/debian/rootfs" \
        "$PREFIX/var/lib/proot-distro/installed-rootfs/debian"; do
        if [ -d "$dir" ]; then HB_ROOTFS="$dir"; break; fi
    done
fi
HB_ROOTFS="${HB_ROOTFS:-$PREFIX/var/lib/proot-distro/containers/debian/rootfs}"
SRC="${HB_SRC:-$HB_ROOTFS/opt/home-buddy/infra/android}"
SVDIR="${SVDIR:-$PREFIX/var/service}"
PGDATA="$PREFIX/var/lib/postgresql"
CONF_DIR="$HOME_DIR/.config/home-buddy"

log() { printf '\n\033[1m== %s\033[0m\n' "$*"; }
warn() { printf '\033[33m!! %s\033[0m\n' "$*"; }

[ -d "$SRC" ] || { echo "bootstrap: $SRC not found — clone the repo inside proot first (Phase 4)" >&2; exit 1; }
command -v sv >/dev/null 2>&1 || { echo "bootstrap: install termux-services first (pkg install termux-services)" >&2; exit 1; }

log "runit services → $SVDIR"
mkdir -p "$SVDIR"
for name in postgres crond bot sshd pgweb; do
    dest="$SVDIR/$name"
    mkdir -p "$dest"
    install -m 755 "$SRC/sv/$name/run" "$dest/run"
    if [ -d "$SRC/sv/$name/log" ]; then
        mkdir -p "$dest/log"
        install -m 755 "$SRC/sv/$name/log/run" "$dest/log/run"
    fi
done

# A service with a `down` file is installed but not started. Hold back the two that cannot work
# yet rather than letting them crash-loop.
if [ -f "$PGDATA/PG_VERSION" ]; then
    rm -f "$SVDIR/postgres/down"
else
    touch "$SVDIR/postgres/down"
    warn "postgres: no cluster at $PGDATA yet (Phase 3: initdb) — service left down"
fi
rm -f "$SVDIR/crond/down"
# pgweb stays off until you run hb-setup-pgweb (it needs a login and a read-only role first).
[ -f "$CONF_DIR/pgweb.env" ] || touch "$SVDIR/pgweb/down"
# sshd gets our run file (it waits for the Tailscale address after a reboot); make sure it is on so
# remote access comes back after a reboot. (If you started `sshd` by hand earlier, the service
# cannot bind the port until that copy is gone: `pkill sshd`, then reconnect.)
if [ -d "$SVDIR/sshd" ]; then
    rm -f "$SVDIR/sshd/down"
else
    warn "sshd: no service found (pkg install openssh termux-services) - remote access will not survive a reboot"
fi
BOT_ENV="$HB_ROOTFS/opt/home-buddy/.env"
if [ ! -f "$BOT_ENV" ]; then
    touch "$SVDIR/bot/down"
    warn "bot: /opt/home-buddy/.env is missing (Phase 4) — service left down"
elif ! grep -Eq '^TELEGRAM_BOT_TOKEN=.+' "$BOT_ENV"; then
    # An empty token makes the bot exit at startup, and runit would restart it in a tight loop.
    touch "$SVDIR/bot/down"
    warn "bot: TELEGRAM_BOT_TOKEN is empty in .env (the cutover decision) — service left down"
else
    rm -f "$SVDIR/bot/down"
fi

log "boot hook"
mkdir -p "$HOME_DIR/.termux/boot"
install -m 755 "$SRC/boot/start-services" "$HOME_DIR/.termux/boot/start-services"
# Another boot script starting sshd/crond/postgres by hand fights the supervisor: after a reboot
# the hand-started copy holds the port or pid file and the runit service fails in a loop.
for f in "$HOME_DIR/.termux/boot/"*; do
    name="$(basename "$f")"
    [ -f "$f" ] && [ "$name" != "start-services" ] || continue
    if grep -qE '(^|[^[:alnum:]_])(sshd|crond|postgres)([^[:alnum:]_]|$)' "$f"; then
        warn "boot script $name also starts sshd/crond/postgres — the supervisor already does. Move it aside: mv ~/.termux/boot/$name ~/boot-legacy/"
    fi
done

log "commands → ~/bin"
mkdir -p "$HOME_DIR/bin" "$HOME_DIR/logs"
install -m 755 "$SRC/watchdog.sh" "$HOME_DIR/bin/hb-watchdog"
install -m 755 "$SRC/notify.sh" "$HOME_DIR/bin/hb-notify"
install -m 755 "$SRC/digest.sh" "$HOME_DIR/bin/hb-digest"
install -m 755 "$SRC/set-ai-key.sh" "$HOME_DIR/bin/hb-set-ai-key"
install -m 755 "$SRC/backup.sh" "$HOME_DIR/bin/hb-backup"
install -m 755 "$SRC/restore.sh" "$HOME_DIR/bin/hb-restore-drill"
install -m 755 "$SRC/set-backup-key.sh" "$HOME_DIR/bin/hb-set-backup-key"
install -m 755 "$SRC/update-termux.sh" "$HOME_DIR/bin/hb-update-termux"
install -m 755 "$SRC/deploy.sh" "$HOME_DIR/bin/home-buddy-deploy"
install -m 755 "$SRC/setup-pgweb.sh" "$HOME_DIR/bin/hb-setup-pgweb"

log "shell environment"
# Login shells (an interactive ssh session, or `ssh phone 'bash -lc "sv status bot"'`) get SVDIR and
# ~/bin on PATH from here. A bare `ssh phone sv status bot` does not read either file on Termux
# and fails with "unable to change to service directory" - wrap it in `bash -lc`.
for rc in "$HOME_DIR/.bashrc" "$HOME_DIR/.profile"; do
    touch "$rc"
    sed -i '/^# BEGIN home-buddy shell/,/^# END home-buddy shell/d' "$rc"
    cat >> "$rc" <<EOF
# BEGIN home-buddy shell
export SVDIR="$SVDIR"
case ":\$PATH:" in *":$HOME_DIR/bin:"*) ;; *) export PATH="\$PATH:$HOME_DIR/bin" ;; esac
# END home-buddy shell
EOF
done

log "config"
mkdir -p "$CONF_DIR"
chmod 700 "$CONF_DIR"
if [ -f "$CONF_DIR/android.env" ]; then
    echo "keeping existing $CONF_DIR/android.env"
else
    install -m 600 "$SRC/android.env.example" "$CONF_DIR/android.env"
    warn "fill in $CONF_DIR/android.env (PGPASSWORD, RESTIC_*, HC_*) — watchdog and backup need it"
fi
chmod 600 "$CONF_DIR/android.env"

if ! command -v age >/dev/null 2>&1; then
    warn "age is not installed: encrypted Telegram backups need it (pkg install age)"
fi

log "crontab"
# Replace only our own block; anything else in the user's crontab is kept.
existing="$(crontab -l 2>/dev/null | sed '/^# BEGIN home-buddy/,/^# END home-buddy/d' || true)"
{
    [ -n "$existing" ] && printf '%s\n' "$existing"
    cat <<EOF
# BEGIN home-buddy (managed by infra/android/bootstrap.sh — edit there)
PATH=$PREFIX/bin:$HOME_DIR/bin
TZ=Asia/Jakarta
*/2 * * * * $HOME_DIR/bin/hb-watchdog >> $HOME_DIR/logs/watchdog.log 2>&1
30 2 * * * $HOME_DIR/bin/hb-backup --scheduled >> $HOME_DIR/logs/backup.log 2>&1
0 8 * * * $HOME_DIR/bin/hb-digest >> $HOME_DIR/logs/digest.log 2>&1
# END home-buddy
EOF
} | crontab -
crontab -l | sed -n '/^# BEGIN home-buddy/,/^# END home-buddy/p'

log "done"
cat <<EOF
runit picks new services up within ~5 s if it is running. If it is not (first run):
  . $PREFIX/etc/profile.d/start-services.sh
Then check:
  sv status postgres bot crond sshd
EOF
