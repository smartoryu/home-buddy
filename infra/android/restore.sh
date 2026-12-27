#!/data/data/com.termux/files/usr/bin/sh
# Prove a backup can be restored, without touching the live database. Installed as
# ~/bin/hb-restore-drill.
#
#   hb-restore-drill backup.dump                      restore into a scratch database, compare
#   hb-restore-drill backup.dump.age --identity KEY   decrypt first (see below)
#   hb-restore-drill backup.dump --keep               leave the scratch database for inspection
#
# A backup you have never restored is only a hope. This restores the file into a throwaway
# database (hb_restore_test), then lists every table with its row count in the backup and in the
# live database. Differences are normal when you recorded something after the backup was taken;
# what matters is that the restore worked, every table is there, and the schema version matches.
#
# Decrypting: the phone deliberately does not hold the private key. The usual way is on your
# computer, where the key is:
#     age -d -i hb-backup-key.txt homebuddy-....dump.age > homebuddy.dump
#     scp -P 8022 homebuddy.dump hb-phone:~/
#     ssh hb-phone 'bash -lc "hb-restore-drill ~/homebuddy.dump"'
# --identity decrypts on the phone instead; copy the key over only for the drill and delete it.
#
# For a real recovery (new phone), see "Restoring after a disaster" in
# docs/guide-android-from-scratch.md.
#
# Exit codes: 0 restore ok and schema matches, 1 restore failed or tables missing, 2 usage error.

set -u

FILE=""
IDENTITY=""
KEEP=false
while [ "$#" -gt 0 ]; do
    case "$1" in
        --identity)
            [ "$#" -ge 2 ] || { echo "hb-restore-drill: --identity needs a file" >&2; exit 2; }
            IDENTITY="$2"; shift 2 ;;
        --keep) KEEP=true; shift ;;
        -h | --help) sed -n '2,26p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        -*) echo "hb-restore-drill: unknown option: $1" >&2; exit 2 ;;
        *) [ -z "$FILE" ] || { echo "hb-restore-drill: one file at a time" >&2; exit 2; }; FILE="$1"; shift ;;
    esac
done
[ -n "$FILE" ] || { echo "usage: hb-restore-drill <backup.dump | backup.dump.age --identity KEY> [--keep]" >&2; exit 2; }
[ -f "$FILE" ] || { echo "hb-restore-drill: no such file: $FILE" >&2; exit 2; }

HOME_DIR="${HOME:-/data/data/com.termux/files/home}"
ENV_FILE="${HB_ENV_FILE:-$HOME_DIR/.config/home-buddy/android.env}"
SCRATCH="${HB_SCRATCH_DB:-hb_restore_test}"
if [ -f "$ENV_FILE" ]; then
    set -a
    # shellcheck disable=SC1090
    . "$ENV_FILE"
    set +a
fi
DB="${PGDATABASE:-homebuddy}"

# Administrative work (create/drop the scratch database) runs as the local superuser over the
# socket; the app role is not allowed to create databases, on purpose.
admin() { env -u PGHOST -u PGPORT -u PGUSER -u PGPASSWORD -u PGDATABASE PGOPTIONS="-c client_min_messages=warning" psql -X -qtA -d postgres "$@"; }
# Reads the live database as the app role, over TCP, exactly like the bot does.
live() { psql -X -qtA -h "${PGHOST:-127.0.0.1}" -p "${PGPORT:-5432}" -U "${PGUSER:-homebuddy}" -d "$DB" "$@"; }
scratch() { env -u PGHOST -u PGPORT -u PGUSER -u PGPASSWORD -u PGDATABASE psql -X -qtA -d "$SCRATCH" "$@"; }

work=""
errfile="$(mktemp)"
cleanup() {
    rm -f "$errfile"
    [ -z "$work" ] || rm -f "$work"
    if [ "$KEEP" = false ]; then
        admin -c "drop database if exists \"$SCRATCH\"" >/dev/null 2>&1
    fi
}
trap cleanup EXIT

dump="$FILE"
case "$FILE" in
    *.age)
        [ -n "$IDENTITY" ] || { echo "hb-restore-drill: an encrypted backup needs --identity KEY (or decrypt it on your computer, see --help)" >&2; exit 2; }
        command -v age >/dev/null 2>&1 || { echo "hb-restore-drill: age is not installed (pkg install age)" >&2; exit 1; }
        work="$(mktemp)"
        chmod 600 "$work"
        echo "decrypting…"
        age -d -i "$IDENTITY" -o "$work" "$FILE" || { echo "hb-restore-drill: could not decrypt (wrong key?)" >&2; exit 1; }
        dump="$work" ;;
esac

echo "checking the archive…"
pg_restore --list "$dump" >/dev/null 2>&1 || { echo "hb-restore-drill: not a valid PostgreSQL archive" >&2; exit 1; }

echo "restoring into a scratch database ($SCRATCH)…"
admin -c "drop database if exists \"$SCRATCH\"" >/dev/null || { echo "hb-restore-drill: cannot reach the local PostgreSQL" >&2; exit 1; }
admin -c "create database \"$SCRATCH\"" >/dev/null || { echo "hb-restore-drill: cannot create the scratch database" >&2; exit 1; }
if ! env -u PGHOST -u PGPORT -u PGUSER -u PGPASSWORD -u PGDATABASE \
    pg_restore --no-owner --no-privileges --exit-on-error -d "$SCRATCH" "$dump" 2>"$errfile"; then
    echo "hb-restore-drill: RESTORE FAILED:" >&2
    head -n 5 "$errfile" >&2
    exit 1
fi

echo
printf '%-24s %10s %10s\n' "table" "backup" "live now"
missing=0
differ=0
total=0
for t in $(live -c "select tablename from pg_tables where schemaname = 'public' order by 1"); do
    total=$((total + 1))
    in_live="$(live -c "select count(*) from \"$t\"" 2>/dev/null || echo '?')"
    in_backup="$(scratch -c "select count(*) from \"$t\"" 2>/dev/null || echo '')"
    if [ -z "$in_backup" ]; then
        missing=$((missing + 1))
        printf '%-24s %10s %10s   MISSING from the backup\n' "$t" "-" "$in_live"
    elif [ "$in_backup" != "$in_live" ]; then
        differ=$((differ + 1))
        printf '%-24s %10s %10s   differs\n' "$t" "$in_backup" "$in_live"
    else
        printf '%-24s %10s %10s\n' "$t" "$in_backup" "$in_live"
    fi
done

v_live="$(live -c "select version_num from alembic_version" 2>/dev/null)"
v_backup="$(scratch -c "select version_num from alembic_version" 2>/dev/null)"
echo
echo "schema version: backup ${v_backup:-none}, live ${v_live:-none}"

if [ "$total" -eq 0 ]; then
    echo "RESULT: FAILED, the live database has no tables to compare with" >&2
    exit 1
fi
if [ "$missing" -gt 0 ]; then
    echo "RESULT: FAILED, $missing of $total tables are missing from the backup" >&2
    exit 1
fi
if [ "$v_backup" != "$v_live" ]; then
    echo "RESULT: restored, but the schema version differs (the backup is from another version of the app)"
    exit 0
fi
if [ "$differ" -eq 0 ]; then
    echo "RESULT: OK, all $total tables restored and every row count matches the live database."
else
    echo "RESULT: OK, all $total tables restored. $differ differ from the live database (normal if you recorded things after the backup was taken)."
fi
[ "$KEEP" = true ] && echo "scratch database kept: psql -d $SCRATCH   (drop it with: dropdb $SCRATCH)"
exit 0
