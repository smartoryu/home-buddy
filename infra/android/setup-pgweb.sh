#!/data/data/com.termux/files/usr/bin/sh
# Set up pgweb, a browser UI for the database. Installed as ~/bin/hb-setup-pgweb.
#
#   hb-setup-pgweb             install (or repair) it and start it
#   hb-setup-pgweb --login     show the address and the login again
#   hb-setup-pgweb --remove    stop it, delete the binary, the login and the read-only role
#
# What it does: downloads the pinned pgweb release (checksum verified), creates a Postgres role
# "hb_readonly" that can only SELECT, writes its random password and a random web login to
# ~/.config/home-buddy/pgweb.env (mode 600), and turns the runit service on. It listens on the
# phone's loopback only; open it from your computer with an SSH tunnel:
#   ssh -L 8081:127.0.0.1:8081 hb-phone     then browse to http://localhost:8081
#
# Exit codes: 0 done, 1 failed, 2 usage error.

set -u

VERSION="${PGWEB_VERSION:-0.17.0}"
SHA256="${PGWEB_SHA256:-945cb05ed683e802274369f161afbb644947f9087184e4e52e9b2725f2c622e0}"
URL="https://github.com/sosedoff/pgweb/releases/download/v$VERSION/pgweb_linux_arm64.zip"
HOME_DIR="${HOME:-/data/data/com.termux/files/home}"
PREFIX="${PREFIX:-/data/data/com.termux/files/usr}"
SVDIR="${SVDIR:-$PREFIX/var/service}"
CONF_DIR="${HB_CONF_DIR:-$HOME_DIR/.config/home-buddy}"
CONF="$CONF_DIR/pgweb.env"
BIN="$HOME_DIR/bin/pgweb"
DB="${PGDATABASE:-homebuddy}"
PORT="${PGWEB_PORT:-8081}"

die() { echo "hb-setup-pgweb: $*" >&2; exit "${2:-1}"; }
say() { echo "• $*"; }
random() { head -c 64 /dev/urandom | od -An -tx1 | tr -d ' \n' | cut -c1-"${1:-24}"; }
psql_admin() { _db="$1"; shift; psql -X -qtA -v ON_ERROR_STOP=1 -d "$_db" "$@" 2>&1; }

show_login() {
    [ -f "$CONF" ] || die "pgweb is not set up yet: run hb-setup-pgweb" 2
    # shellcheck disable=SC1090
    . "$CONF"
    cat <<EOT

pgweb is on the phone at 127.0.0.1:$PORT (not reachable from the network).

  1. On your computer:   ssh -L $PORT:127.0.0.1:$PORT hb-phone
  2. Browse to:          http://localhost:$PORT
  3. Log in with         user: $PGWEB_USER
                         password: $PGWEB_PASS

It can only read (hb_readonly role + pgweb --readonly).
EOT
}

remove() {
    sv down "$SVDIR/pgweb" 2>/dev/null
    touch "$SVDIR/pgweb/down" 2>/dev/null
    rm -f "$BIN" "$CONF"
    psql -X -qtA -d "$DB" -c "DROP OWNED BY hb_readonly" >/dev/null 2>&1
    psql -X -qtA -d postgres -c "DROP ROLE IF EXISTS hb_readonly" >/dev/null 2>&1
    say "pgweb stopped and removed, read-only role dropped"
    exit 0
}

case "${1:-}" in
    --login) show_login; exit 0 ;;
    --remove) remove ;;
    "") ;;
    *) die "usage: hb-setup-pgweb [--login|--remove]" 2 ;;
esac

[ -d "$SVDIR/pgweb" ] || die "no pgweb service yet: run bootstrap.sh first (home-buddy-deploy does it)" 2
command -v psql >/dev/null 2>&1 || die "psql not found" 2
pg_isready -q -h 127.0.0.1 -p 5432 || die "postgres is not running"

# 1. the binary
if [ -x "$BIN" ] && "$BIN" --version 2>/dev/null | grep -q "v$VERSION"; then
    say "pgweb v$VERSION already installed"
else
    tmp="$(mktemp -d "${TMPDIR:-$PREFIX/tmp}/pgweb.XXXXXX")" || die "no temp directory"
    trap 'rm -rf "$tmp"' EXIT
    say "downloading pgweb v$VERSION"
    curl -fsSL -o "$tmp/pgweb.zip" "$URL" || die "download failed: $URL"
    got="$(sha256sum "$tmp/pgweb.zip" | cut -d' ' -f1)"
    [ "$got" = "$SHA256" ] || die "checksum mismatch (got $got): refusing to install"
    unzip -o -q "$tmp/pgweb.zip" -d "$tmp" || die "unzip failed"
    mkdir -p "$HOME_DIR/bin"
    install -m 755 "$tmp/pgweb_linux_arm64" "$BIN" || die "could not install $BIN"
    say "installed $BIN"
fi

# 2. the login: kept if it already exists, so re-running never changes your password
mkdir -p "$CONF_DIR"
chmod 700 "$CONF_DIR"
if [ -f "$CONF" ]; then
    # shellcheck disable=SC1090
    . "$CONF"
else
    PGWEB_USER="buddy"
    PGWEB_PASS="$(random 24)"
    PGWEB_DB_PASS="$(random 32)"
    ( umask 077
      printf 'PGWEB_USER=%s\nPGWEB_PASS=%s\nPGWEB_DB_PASS=%s\nPGWEB_PORT=%s\n' \
          "$PGWEB_USER" "$PGWEB_PASS" "$PGWEB_DB_PASS" "$PORT" > "$CONF" )
    say "wrote $CONF"
fi
chmod 600 "$CONF"

# 3. the read-only role (idempotent; also resets its password to the one in the file)
out="$(psql_admin postgres -c "DO \$\$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'hb_readonly') THEN
        CREATE ROLE hb_readonly LOGIN;
    END IF;
END \$\$;" -c "ALTER ROLE hb_readonly WITH LOGIN PASSWORD '$PGWEB_DB_PASS' NOSUPERUSER NOCREATEDB NOCREATEROLE" \
    -c "ALTER ROLE hb_readonly SET default_transaction_read_only = on" \
    -c "GRANT CONNECT ON DATABASE \"$DB\" TO hb_readonly")" || die "creating the read-only role failed: $out"
out="$(psql_admin "$DB" \
    -c "GRANT USAGE ON SCHEMA public TO hb_readonly" \
    -c "GRANT SELECT ON ALL TABLES IN SCHEMA public TO hb_readonly" \
    -c "ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO hb_readonly" \
    -c "ALTER DEFAULT PRIVILEGES FOR ROLE homebuddy IN SCHEMA public GRANT SELECT ON TABLES TO hb_readonly")" \
    || die "granting read access failed: $out"
say "read-only role hb_readonly is ready"

# 4. start it
rm -f "$SVDIR/pgweb/down"
sv restart "$SVDIR/pgweb" >/dev/null 2>&1 || sv up "$SVDIR/pgweb" >/dev/null 2>&1
n=0
until curl -s -o /dev/null -m 2 "http://127.0.0.1:$PORT/"; do
    n=$((n + 1))
    [ "$n" -ge 15 ] && die "pgweb did not come up: check $SVDIR/pgweb (sv status pgweb)"
    sleep 1
done
say "pgweb is running"
show_login
