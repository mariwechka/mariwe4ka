#!/usr/bin/env bash
# Restore a backup: deployment/restore.sh deployment/backups/ats-YYYYmmddTHHMMSSZ.sql.gz
# Imports and checks an isolated database before stopping writers and swapping it in.
set -euo pipefail
cd "$(dirname "$0")/.."
FILE=${1:?usage: restore.sh <backup.sql.gz>}
dc=(docker compose -f deployment/docker-compose.yml --env-file "${ATS_HOST_ENV_FILE:-.env}")
psql_db() { "${dc[@]}" exec -T postgres psql -X -v ON_ERROR_STOP=1 -U ats "$@"; }

gzip -t -- "$FILE"
staged="ats_restore_$(date -u +%Y%m%d%H%M%S)_$$"
previous="ats_previous_$(date -u +%Y%m%d%H%M%S)_$$"
psql_db -d postgres -c "CREATE DATABASE $staged OWNER ats;"
trap 'psql_db -d postgres -c "DROP DATABASE IF EXISTS $staged;" >/dev/null' EXIT
gunzip -c -- "$FILE" | psql_db -d "$staged" -q --single-transaction -f -
psql_db -d "$staged" --single-transaction -f - <<'SQL'
SELECT version_num FROM alembic_version;
SELECT count(*) FROM candles;
DELETE FROM kv WHERE key IN ('live_permission', 'worker_status', 'experimental_status', 'telegram_status', 'close_requests');
UPDATE virtual_accounts SET status = 'paused' WHERE kind = 'experimental' AND status = 'running';
DELETE FROM kv WHERE key LIKE 'experimental_control.%' AND value->>'action' IN ('pause', 'resume');
INSERT INTO kv (key, value, updated_at) VALUES
  ('control.desired_mode', '{"v":"paper"}', now()),
  ('control.paused', '{"v":true}', now()),
  ('control.reset', '{"v":{}}', now())
ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = EXCLUDED.updated_at;
SQL
running=$("${dc[@]}" ps --status running --services)
restart_services() {
  for service in api worker research experimental backup telegram; do
    if grep -Fxq "$service" <<< "$running"; then
      "${dc[@]}" --profile telegram start "$service" || return
    fi
  done
}
# Explicit profile includes Telegram even when it was originally started with a profile.
"${dc[@]}" --profile telegram stop worker experimental telegram api research backup
if ! psql_db -d postgres --single-transaction -f - <<SQL
ALTER DATABASE ats RENAME TO $previous;
ALTER DATABASE $staged RENAME TO ats;
SQL
then
  restart_services
  exit 1
fi
trap - EXIT
echo "Restored in paused Paper mode. Previous database retained as $previous."
restart_services
