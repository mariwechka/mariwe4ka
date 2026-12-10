"""Small Capital Challenge: $10 virtual start, $100 target, 7-day main horizon (also 24h/3d/14d/30d), no top-ups.

Four independent profiles, each with its own virtual account, journal and statistics. Every profile is
sized and gated by the system's own RiskEngine with limits = the user's CURRENT risk limits tightened by
the profile (never loosened; leverage 1; HARD caps from the environment). Breaker trips are never reset
automatically. Profiles trade ONLY research strategies that passed every check and were approved by the
user, in their approved market states. With none available every profile HOLDs and logs why.
The aggressive profile is research-only by construction: this module has no path to a live exchange.
"""
from __future__ import annotations

import logging
import numpy as np
from sqlalchemy import func, select

from backend import state as st_keys
from core.types import Action, Decision, MarketInfo, MarketSnapshot
from database.models import VirtualAccount
from research import regime
from research.market import FEES, OKXPublic
from research.virtual import close_position, config_hash, equity, event, now_ms, open_position, protective_check, save
from risk_management.engine import RiskEngine, RiskLimits, RiskState
from strategies.validated import ValidatedStrategy, select_for

log = logging.getLogger("research.challenge")
START, TARGET, MAIN_DAYS = 10.0, 100.0, 7
HORIZONS = {"24h": 1, "3d": 3, "7d": 7, "14d": 14, "30d": 30}
PROFILES = {
    "conservative": {"max_risk_per_trade": 0.0025, "max_drawdown": 0.10, "max_daily_loss": 0.02, "max_slippage_bps": 10.0, "trades": True},
    "balanced": {"max_risk_per_trade": 0.005, "max_drawdown": 0.15, "max_daily_loss": 0.03, "max_slippage_bps": 15.0, "trades": True},
    "aggressive": {"max_risk_per_trade": 0.02, "max_drawdown": 0.35, "max_daily_loss": 0.05, "max_slippage_bps": 20.0, "trades": True},
    "research_only": {"max_risk_per_trade": 0.0025, "max_drawdown": 0.10, "max_daily_loss": 0.02, "max_slippage_bps": 10.0, "trades": False},
}


def effective_limits(user: RiskLimits, profile: dict, hard_max_risk: float) -> RiskLimits:
    """Profile can only TIGHTEN the user's current limits."""
    upd = {k: min(getattr(user, k), v) for k, v in profile.items() if k in RiskLimits.model_fields}
    upd["max_risk_per_trade"] = min(upd["max_risk_per_trade"], hard_max_risk)
    upd["max_leverage"] = 1.0
    upd["max_open_positions"] = 1
    return user.model_copy(update=upd)


async def ensure(db, settings) -> list[int]:
    """Create the first challenge run (all four profiles) if none exists. New runs only via the API (user)."""
    async with db.session() as s:
        n = (await s.execute(select(func.count()).select_from(VirtualAccount).where(VirtualAccount.kind == "challenge"))).scalar()
    return [] if n else await start_run(db, settings, 1)


async def start_run(db, settings, run: int) -> list[int]:
    user = RiskLimits(**(await db.kv_get(st_keys.RISK_LIMITS, {})))
    ids = []
    for name, prof in PROFILES.items():
        lim = effective_limits(user, prof, settings.hard_max_risk_per_trade)
        cfg = {"profile": name, "start": START, "target": TARGET, "main_days": MAIN_DAYS, "horizons": HORIZONS,
               "limits": lim.model_dump(), "trades": prof["trades"], "top_ups": "forbidden", "leverage": 1.0,
               "sources": "research experiments with status=passed AND approval=approved, in approved market states" if prof["trades"]
               else "none: records signals and forecasts, never trades", "fees": FEES}
        acc = VirtualAccount(kind="challenge", name=f"{name} run {run}", profile=name, run=run, config=cfg, config_hash=config_hash(cfg),
                             version="challenge-v1", start_balance=START, cash=START, position={},
                             state={"risk": RiskState().to_dict(), "checkpoints": {}, "bars": {}}, stats={})
        async with db.session() as s, s.begin():
            s.add(acc)
            await s.flush()
            ids.append(acc.id)
        await event(db, acc.id, "start", {"config_hash": acc.config_hash, "limits": cfg["limits"]})
    return ids


async def approved(db) -> list[ValidatedStrategy]:
    from database.models import ResearchExperiment
    async with db.session() as s:
        rows = (await s.execute(select(ResearchExperiment).where(ResearchExperiment.status == "passed",
                                                                 ResearchExperiment.approval == "approved"))).scalars().all()
    out = []
    for r in rows:
        v = ValidatedStrategy(r.id, r.strategy, r.timeframe, r.params, r.approved_regimes or [])
        v.symbol, v.market = r.symbol, r.market
        out.append(v)
    return out


async def step(db, mkt: OKXPublic, acc: VirtualAccount, root: str, settings) -> None:
    cfg, st = acc.config, dict(acc.state)
    lim = RiskLimits(**cfg["limits"])
    risk = RiskEngine(lim, RiskState.from_dict(st["risk"]), hard_max_risk=settings.hard_max_risk_per_trade)
    mark = None
    if acc.position:
        await protective_check(db, mkt, acc)
    if acc.position:
        b = await mkt.book(acc.position["symbol"], acc.position["market"])
        mark = (b["bids"][0][0] + b["asks"][0][0]) / 2
    eq = equity(acc, mark)
    was = risk.state.breaker
    risk.on_equity(eq)
    if risk.state.breaker and not was:
        await event(db, acc.id, "breaker", {"reason": risk.state.breaker_reason, "equity": eq,
                                           "note": "never reset automatically; new entries blocked for this run"})
    elapsed = (now_ms() - acc.started_at.timestamp() * 1000) / 86400_000
    for h, days in HORIZONS.items():
        if elapsed >= days and h not in st["checkpoints"]:
            st["checkpoints"][h] = {"equity": eq, "reached_target": eq >= TARGET}
            await event(db, acc.id, "checkpoint", {"horizon": h, "equity": eq})
    if now_ms() - st.get("last_equity_ms", 0) >= 600_000:
        st["last_equity_ms"] = now_ms()
        await event(db, acc.id, "equity", {"equity": eq, "cash": acc.cash, "in_position": bool(acc.position)})
    if elapsed >= max(HORIZONS.values()):
        if acc.position:
            await close_position(db, mkt, acc, "challenge ended (30 days)")
        acc.status = "finished"
    elif cfg["trades"]:
        await _trade(db, mkt, acc, root, risk, st, eq)
    st["risk"] = risk.state.to_dict()
    acc.state = st
    acc.stats = {"equity": eq, "progress": (eq - START) / (TARGET - START), "drawdown": risk.drawdown(eq),
                 "days_elapsed": elapsed, "days_left_main": max(0.0, MAIN_DAYS - elapsed), "breaker": risk.state.breaker,
                 "breaker_reason": risk.state.breaker_reason}
    await save(db, acc)


async def _trade(db, mkt, acc, root, risk: RiskEngine, st: dict, eq: float) -> None:
    srcs = await approved(db)
    if not srcs:
        if now_ms() - st.get("last_hold_ms", 0) >= 3600_000:
            st["last_hold_ms"] = now_ms()
            await event(db, acc.id, "hold", {"reason": "no research strategy has passed every check and been approved by the user: "
                                                       "no statistically supported edge, so no trade"})
        return
    for v in srcs:
        # shortcut: validated strategies that need BTC as a reference series are not supported here yet; add when one passes
        df = await mkt.dl.update(v.symbol, v.timeframe)
        key = f"{v.exp_id}"
        if st["bars"].get(key) == int(df["ts"].iat[-1]):
            continue
        st["bars"][key] = int(df["ts"].iat[-1])
        prev, cur, stop_d, tp_d = v.targets(df)
        state_now = regime.current(df)
        pos = acc.position
        if pos and pos.get("source") == v.name and cur != pos["dir"]:
            await close_position(db, mkt, acc, f"{v.name}: target {cur:+d} != position {pos['dir']:+d}", risk.limits.max_slippage_bps * 2)
            continue
        if cur == 0 or cur == prev or acc.position:
            continue
        chosen, why = select_for([v], state_now)
        if not chosen:
            await event(db, acc.id, "hold", {"source": v.name, "reason": why})
            continue
        ins = await mkt.instrument(v.symbol, v.market)
        book = await mkt.book(v.symbol, v.market)
        bid, ask = book["bids"][0][0], book["asks"][0][0]
        mid = (bid + ask) / 2
        snap = MarketSnapshot(v.symbol, book["ts"], bid, ask, mid,
                              bid_depth=sum(q for p, q in book["bids"] if p >= mid * 0.99),
                              ask_depth=sum(q for p, q in book["asks"] if p <= mid * 1.01))
        info = MarketInfo(v.symbol, ins.min_qty, ins.qty_step, 0.0, ins.tick, ins.shorts, ins.taker, FEES[v.market]["maker"])
        d = Decision(Action.LONG if cur > 0 else Action.SHORT, v.symbol, 1.0, [f"{v.name} fresh entry in state {state_now}"],
                     entry=mid, stop_loss=mid - cur * stop_d, take_profit=mid + cur * (tp_d if np.isfinite(tp_d) else 10 * stop_d),
                     strategy=v.name)
        verdict = risk.evaluate(d, eq, acc.cash, [], snap, info)
        if not verdict.approved:
            await event(db, acc.id, "reject", {"source": v.name, "reasons": verdict.reasons, "checks": verdict.checks})
            continue
        ok, msg = await open_position(db, mkt, acc, symbol=v.symbol, market=v.market, direction=cur, qty=verdict.qty, stop_d=stop_d,
                                      tp_d=tp_d if np.isfinite(tp_d) else None, reason="; ".join(d.reasons + verdict.reasons),
                                      max_slip_bps=risk.limits.max_slippage_bps, decided_ms=now_ms(), source=v.name)
        if ok:
            risk.record_order()


async def note_signal(db, forward_acc: VirtualAccount, target: int, price: float, result: str) -> None:
    """A forward candidate fired: every challenge profile logs why it does NOT follow it."""
    async with db.session() as s:
        accs = (await s.execute(select(VirtualAccount).where(VirtualAccount.kind == "challenge", VirtualAccount.status == "running"))).scalars().all()
    for a in accs:
        why = ("research-only profile: records signals, never trades" if not a.config.get("trades") else
               f"{forward_acc.name} is a forward-test candidate, not a validated strategy (research status: rejected)")
        await event(db, a.id, "hold", {"signal": forward_acc.name, "target": target, "price": price, "reason": why})
