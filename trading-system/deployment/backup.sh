#!/bin/sh
# Daily compressed pg_dump with retention. Runs inside the `backup` container,
# or on the host: docker compose -f deployment/docker-compose.yml exec backup /bin/sh /backup.sh
set -eu
umask 077
TS=$(date -u +%Y%m%dT%H%M%SZ)
OUT=/backups/ats-$TS.sql.gz
WORK=$(mktemp -d /backups/.dump.XXXXXX)
trap 'rm -f "$WORK/dump.sql" "$WORK/dump.gz"; rmdir "$WORK"' EXIT
pg_dump -h postgres -U ats -d ats --no-owner -f "$WORK/dump.sql"
gzip -9 < "$WORK/dump.sql" > "$WORK/dump.gz"
gzip -t "$WORK/dump.gz"
mv "$WORK/dump.gz" "$OUT"
find /backups -name 'ats-*.sql.gz' -mtime +"${KEEP_DAYS:-14}" -delete
echo "backup ok: $OUT ($(du -h "$OUT" | cut -f1))"
