#!/usr/bin/env bash
# Safe update: backup -> pull -> build -> test inside the new image -> restart.
# If tests fail, the running containers are left untouched.
set -euo pipefail
cd "$(dirname "$0")/.."
DC=(docker compose -f deployment/docker-compose.yml --env-file .env)
if grep -qE '^TELEGRAM_BOT_TOKEN=[^[:space:]#]' .env; then DC+=(--profile telegram); fi
echo "1/5 backup"; "${DC[@]}" exec -T backup /bin/sh /backup.sh
echo "2/5 pull";   git pull --ff-only
echo "3/5 build";  "${DC[@]}" build --build-arg DEV=1
echo "4/5 test";   "${DC[@]}" run --rm --no-deps -e RUN_NETWORK_TESTS=0 -e OMP_NUM_THREADS=2 api python -m pytest -q -x tests
echo "5/5 restart"; "${DC[@]}" up -d --remove-orphans --wait
"${DC[@]}" ps
