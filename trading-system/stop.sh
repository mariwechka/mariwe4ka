#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
docker compose -f deployment/docker-compose.yml --env-file .env --profile telegram stop
