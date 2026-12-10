#!/usr/bin/env bash
# Host-side checks of secret storage. Run from trading-system/: deployment/check_secrets.sh
set -uo pipefail
cd "$(dirname "$0")/.."
fail=0
ok()   { echo "  ok   $*"; }
bad()  { echo "  FAIL $*"; fail=1; }
[ -f .env ] || { echo "no .env"; exit 1; }
perm=$(stat -c %a .env)
[ "$perm" = "600" ] || [ "$perm" = "400" ] && ok ".env permissions $perm" || bad ".env permissions $perm (run: chmod 600 .env)"
git check-ignore -q .env && ok ".env ignored by git" || bad ".env NOT ignored by git"
git ls-files --error-unmatch .env >/dev/null 2>&1 && bad ".env is tracked by git" || ok ".env not tracked"
git log --all --format=%H -- .env | grep -q . && bad ".env appears in git history" || ok ".env never committed"
grep -qE '^JWT_SECRET=.{32,}' .env && ok "JWT_SECRET set (32+ chars)" || bad "JWT_SECRET missing or shorter than 32 chars"
grep -qE '^ADMIN_PASSWORD_HASH=scrypt:' .env && ok "admin password hashed (scrypt)" || bad "ADMIN_PASSWORD_HASH missing"
grep -qE '^LIVE_TRADING_ALLOWED=true' .env && echo "  note live trading is ALLOWED by the environment" || ok "LIVE_TRADING_ALLOWED is not true"
grep -qE '^HARD_MAX_LEVERAGE=1([^0-9.]|$)' .env && ok "leverage hard cap 1" || echo "  note HARD_MAX_LEVERAGE is not 1"
echo "Key permissions (trade yes / withdraw no) are checked by the panel: Settings -> Check key."
exit $fail
