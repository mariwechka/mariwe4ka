#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
secrets=${1:-.env.okx-demo}
if [[ ! -f "$secrets" || -L "$secrets" || ! -O "$secrets" ]]; then
  echo "Create a private regular .env.okx-demo owned by the current user." >&2
  exit 1
fi
case "$(stat -c %a "$secrets")" in 400|600) ;; *) echo "Set private file permissions 0600." >&2; exit 1 ;; esac
if grep -qEv '^(#.*|[[:space:]]*|TESTNET_API_(KEY|SECRET|PASSWORD)=[^[:space:]].*)$' "$secrets"; then
  echo "Only the three TESTNET_API variables are accepted." >&2
  exit 1
fi
for field in KEY SECRET PASSWORD; do
  if [[ "$(grep -c "^TESTNET_API_${field}=" "$secrets")" != 1 ]]; then
    echo "Expected one TESTNET_API_${field} entry." >&2
    exit 1
  fi
done
docker build --build-arg DEV=1 -f deployment/Dockerfile -t ats-okx-demo-check:local .
docker run --rm --env-file "$secrets" -e RUN_DEMO_TESTS=1 -e EXCHANGE_ID=okx -e MARKET_TYPE=spot \
  -e LIVE_TRADING_ALLOWED=false ats-okx-demo-check:local python -m pytest -q tests/test_okx_demo.py
