#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
docker compose version
[ -f .env ] || python3 deployment/init_paper_env.py
install -d -m 0700 deployment/backups
bash deployment/check_secrets.sh
