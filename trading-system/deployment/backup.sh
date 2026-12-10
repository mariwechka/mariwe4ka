#!/bin/sh
# Daily compressed pg_dump with retention. Runs inside the `backup` container,
# or on the host: docker compose -f deployment/docker-compose.yml exec backup /bin/sh /backup.sh
set -eu
TS=$(date -u +%Y%m%dT%H%M%SZ)
OUT=/backups/ats-$TS.sql.gz
pg_dump -h postgres -U ats -d ats --no-owner | gzip -9 > "$OUT.tmp"
mv "$OUT.tmp" "$OUT"
# verify the archive is readable before pruning old ones
gzip -t "$OUT"
find /backups -name 'ats-*.sql.gz' -mtime +"${KEEP_DAYS:-14}" -delete
echo "backup ok: $OUT ($(du -h "$OUT" | cut -f1))"
