#!/usr/bin/env bash
# Run in a checked-out trading-system directory as the account that will operate the stack.
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ $# != 2 || ! "$1" =~ ^[a-zA-Z0-9]([a-zA-Z0-9.-]*[a-zA-Z0-9])?$ || ! "$2" =~ ^[^[:space:]@=]+@[^[:space:]@=]+$ ]]; then
  echo "Usage: bash deployment/install_vps.sh trade.example.com admin@example.com" >&2
  exit 2
fi
if ! sudo docker compose version >/dev/null 2>&1; then
  sudo bash deployment/install_ubuntu.sh
fi
[[ -f .env ]] || python3 deployment/init_paper_env.py
bash deployment/check_secrets.sh
python3 - "$1" "$2" <<'PY'
from pathlib import Path
import re
import sys

path = Path(".env")
data = path.read_text(encoding="utf-8")
for key, value in zip(("DOMAIN", "ACME_EMAIL"), sys.argv[1:]):
    data, count = re.subn(rf"^{key}=.*$", lambda _: f"{key}={value}", data, flags=re.M)
    if not count:
        data += f"\n{key}={value}\n"
path.write_text(data, encoding="utf-8")
PY
install -d -m 0700 deployment/backups
sudo systemctl enable --now docker
dc=(sudo docker compose -f deployment/docker-compose.yml --env-file .env)
if grep -qE '^TELEGRAM_BOT_TOKEN=[^[:space:]#]' .env; then dc+=(--profile telegram); fi
"${dc[@]}" up -d --build --wait
"${dc[@]}" ps
echo "Open https://$1/experimental"
