#!/usr/bin/env bash
# Restore a backup: deployment/restore.sh deployment/backups/ats-YYYYmmddTHHMMSSZ.sql.gz
# Stops the worker first so no trading happens against a half-restored database.
set -euo pipefail
cd "$(dirname "$0")/.."
FILE=${1:?usage: restore.sh <backup.sql.gz>}
DC="docker compose -f deployment/docker-compose.yml --env-file .env"
$DC stop worker telegram api
$DC exec -T postgres psql -U ats -d postgres -c "DROP DATABASE IF EXISTS ats WITH (FORCE);" -c "CREATE DATABASE ats OWNER ats;"
gunzip -c "$FILE" | $DC exec -T postgres psql -U ats -d ats -q
$DC up -d api worker
echo "restored $FILE. The worker starts in the mode recorded in the backup, falling back to paper unless all live checks pass."
