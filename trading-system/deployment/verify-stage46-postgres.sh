#!/bin/sh
# Runs in a disposable, offline research container without any live volume.
set -eu
set -- /src/deployment/backups/ats-*.sql.gz
for dump do :; done
test -s "$dump"
tmp=$(mktemp -d)
chown postgres:postgres "$tmp"
export PGHOST="$tmp" PGPORT=5546 PGUSER=postgres
gosu postgres initdb -D "$tmp/db" --auth=trust >"$tmp/init.log" 2>&1
gosu postgres pg_ctl -D "$tmp/db" -o "-h '' -k $tmp -p $PGPORT" -l "$tmp/server.log" -w start >/dev/null
trap 'gosu postgres pg_ctl -D "$tmp/db" -m fast -w stop >/dev/null' EXIT
gzip -t "$dump"
gzip -dc "$dump" >"$tmp/restore.sql"
psql -Xq -v ON_ERROR_STOP=1 -d postgres -c 'CREATE ROLE ats WITH LOGIN' >"$tmp/restore.log" 2>&1
createdb -O ats stage46_restore
if ! psql -Xq -v ON_ERROR_STOP=1 -d stage46_restore -f "$tmp/restore.sql" >>"$tmp/restore.log" 2>&1; then
    echo 'PostgreSQL restore failed in isolation' >&2
    exit 1
fi
printf 'Restored %s\n' "${dump##*/}"
psql -XAt -v ON_ERROR_STOP=1 -d stage46_restore -c 'SELECT count(*) FROM virtual_accounts'
