"""Pre-flight checks that must ALL pass before testnet/live trading is used, at
activation time and again at every worker start. Any failure -> paper trading."""
from __future__ import annotations

import os

from sqlalchemy import func, select

from core.config import Settings
from core.types import Mode
from database.models import PositionRow
from database.session import Database
from exchange_adapters.base import ExchangeError, ExchangeUnavailable
from exchange_adapters.factory import build_adapter
from . import state as st

CONFIRM_PHRASE = "I UNDERSTAND THAT REAL MONEY IS AT RISK"


async def preflight(db: Database, s: Settings, mode: Mode, check_exchange: bool = True) -> dict:
    checks: list[dict] = []

    def add(name: str, ok: bool, detail: str = "") -> None:
        checks.append({"check": name, "ok": bool(ok), "detail": detail})

    risk_state = await db.kv_get(st.RISK_STATE, {})
    add("no kill switch / circuit breaker active", not risk_state.get("kill_switch") and not risk_state.get("breaker"),
        risk_state.get("kill_reason") or risk_state.get("breaker_reason") or "")
    confirmed = await db.kv_get(st.RISK_CONFIRMED)
    limits = await st.get_limits(db)
    add("risk limits reviewed and confirmed by user", bool(confirmed) and confirmed.get("limits") == limits.model_dump(),
        "confirm current limits on the Risk page" if not confirmed else f"confirmed by {confirmed.get('by')}")
    add("leverage within hard cap", limits.max_leverage <= s.hard_max_leverage, f"{limits.max_leverage} <= {s.hard_max_leverage}")

    if mode == Mode.LIVE:
        add("LIVE_TRADING_ALLOWED=true in server environment", s.live_trading_allowed)
        perm = await db.kv_get(st.LIVE_PERMISSION, {})
        add("live permission granted by user and not revoked", perm.get("granted") and not perm.get("revoked"),
            perm.get("revoked_reason", ""))
        min_trades = int(os.environ.get("LIVE_MIN_PAPER_TRADES", "10"))
        async with db.session() as ses:
            n = (await ses.execute(select(func.count()).select_from(PositionRow).where(
                PositionRow.mode == "paper", PositionRow.status == "closed"))).scalar_one()
        add(f"at least {min_trades} closed paper trades", n >= min_trades, f"{n} closed paper trades")
        keys_ok = s.exchange_api_key is not None and s.exchange_api_secret is not None
    else:
        keys_ok = s.testnet_api_key is not None and s.testnet_api_secret is not None
    add(f"{mode} API keys present in environment", keys_ok)

    if check_exchange and keys_ok and all(c["ok"] for c in checks):
        try:
            ad = build_adapter(s, mode)
            try:
                bal = await ad.fetch_balance()
                add("exchange reachable with keys", True, f"{len(bal)} assets")
                perm = await ad.check_key_permissions()
                add("API key has NO withdrawal permission", perm["can_withdraw"] is False, perm["detail"])
                add("API key can trade", perm["can_trade"] is not False, perm["detail"])
            finally:
                await ad.close()
        except (ExchangeError, ExchangeUnavailable) as e:
            add("exchange reachable with keys", False, str(e)[:200])
    elif check_exchange:
        add("exchange connectivity and key permissions", False, "skipped: earlier checks failed")
    return {"mode": str(mode), "ok": all(c["ok"] for c in checks), "checks": checks}
