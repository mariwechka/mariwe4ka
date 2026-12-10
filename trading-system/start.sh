#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
[ -f .env ] || bash setup.sh
dc=(docker compose -f deployment/docker-compose.yml --env-file .env)
if grep -qE '^TELEGRAM_BOT_TOKEN=[^[:space:]#]' .env; then dc+=(--profile telegram); fi
"${dc[@]}" up -d --build --wait
"${dc[@]}" ps
