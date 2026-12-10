"""Forward Testing Engine: frozen research candidates traded in isolated research paper accounts.

* Candidates are experiments that reached the independent stage with validation AND holdout profitable
  and few failed checks (#162 first). They stay REJECTED in the research table: a forward test never
  sets `passed`; it only reports whether the forward data meets the same criteria, for the user to judge.
* At start the configuration (params, data source, execution, sizing, cost model), a hash of it and a
  hash of the strategy code are frozen. Any later change of either stops the test (config/code drift).
  There is no re-optimisation, ever: forward data are new, so the multiple-testing count is the number
  of forward tests (Holm across them), not the 37 800 historical trials.
* Signals: the research logic on OKX candles (same source as research), evaluated on each newly closed
  bar. Execution: the live OKX order book (research.market), 100 % of equity, no leverage.
  Stops/targets are checked against the live book every poll and filled at the book when hit.
"""
from __future__ import annotations

import hashlib
import inspect
import logging
import time

import numpy as np
from sqlalchemy import select

from core.types import TF_SECONDS
from database.models import ResearchExperiment, VirtualAccount, VirtualTrade
from research import engine as E
from research import predictions, regime, stats, strategies
from research.market import FEE_SOURCE, FEES, OKXPublic
from research.runner import load_frame
from research.strategies import SPECS, Features, run_spec
from research.virtual import close_position, config_hash, equity, event, now_ms, open_position, protective_check, save

log = logging.getLogger("research.forward")
START_BALANCE = 1000.0   # large enough that lot rounding does not distort a strategy's returns
FIRST_CANDIDATE = 162
MAX_FORWARD = 6
MAX_FAILED_CHECKS = 4
MAX_SLIP_BPS = 30.0
FAIL_FAST_TRADES = 30


def strategy_version(name: str) -> str:
    src = inspect.getsource(SPECS[name].fn) + inspect.getsource(strategies.levels) + inspect.getsource(strategies.Features)
    return hashlib.sha256(src.encode()).hexdigest()[:16]


def is_candidate(r: ResearchExperiment) -> bool:
    res = r.result or {}
    return (r.stage == "independent" and r.strategy in SPECS and (res.get("validation") or {}).get("total_return", -1) > 0
            and (res.get("holdout") or {}).get("total_return", -1) > 0 and len(r.reasons or []) <= MAX_FAILED_CHECKS)


def signals(cfg: dict, root: str):
    df = load_frame(root, cfg["strategy"], cfg["symbol"], cfg["tf"])
    sig, stop, tp, _ = run_spec(SPECS[cfg["strategy"]], Features(df, cfg["tf"]), cfg["params"])
    return df, sig, stop, tp


async def ensure(db, mkt: OKXPublic, root: str) -> list[int]:
    """Start forward tests for candidates that do not have one yet (idempotent)."""
    async with db.session() as s:
        exps = [r for r in (await s.execute(select(ResearchExperiment))).scalars() if is_candidate(r)]
        started = {a.experiment_id for a in (await s.execute(select(VirtualAccount).where(VirtualAccount.kind == "forward"))).scalars()}
    exps.sort(key=lambda r: (r.id != FIRST_CANDIDATE, len(r.reasons), r.id))
    new = []
    for r in exps:
        if r.id in started or len(started) + len(new) >= MAX_FORWARD:
            continue
        for sym in {r.symbol, "BTC/USDT"} if r.strategy in strategies.NEEDS_REF else {r.symbol}:
            await mkt.dl.update(sym, r.timeframe)
        one_min = await mkt.dl.update(r.symbol, "1m")
        cfg = {"experiment_id": r.id, "strategy": r.strategy, "symbol": r.symbol, "tf": r.timeframe, "market": r.market,
               "params": r.params, "data": "OKX spot candles, closed bars only (same source as the research run)",
               "execution": f"OKX {r.market} live order book, IOC taker, max {MAX_SLIP_BPS:g} bps from touch",
               "sizing": "100% of equity, no leverage", "start_balance": START_BALANCE, "fee_source": FEE_SOURCE,
               "fees": FEES[r.market], "research_costs": vars(E.costs_for(r.symbol, r.market)),
               "research": {k: (r.result or {}).get(k) for k in ("validation", "holdout", "oos")}, "research_reasons": r.reasons}
        df, sig, stop, tp = signals(cfg, root)
        start = now_ms()
        cfg["prob"] = predictions.prob_table(df, r.timeframe, sig, one_min, start)
        tgt = int(sig[-1])
        acc = VirtualAccount(kind="forward", name=f"#{r.id} {r.strategy} {r.symbol} {r.timeframe}", profile=r.strategy,
                             experiment_id=r.id, config=cfg, config_hash=config_hash(cfg), version=strategy_version(r.strategy),
                             start_balance=START_BALANCE, cash=START_BALANCE, position={},
                             # an already-active target at start is not a fresh signal: wait for the next one
                             state={"last_bar_ts": int(df["ts"].iat[-1]), "last_target": tgt, "blocked": tgt,
                                    "market_state": regime.current(df), "start_close": float(df["close"].iat[-1])},
                             stats={})
        async with db.session() as s, s.begin():
            s.add(acc)
            await s.flush()
            new.append(acc.id)
        await event(db, acc.id, "start", {"config_hash": acc.config_hash, "version": acc.version, "market_state": acc.state["market_state"],
                                          "active_target_at_start": tgt})
    return new


async def step(db, mkt: OKXPublic, acc: VirtualAccount, root: str, on_signal=None) -> None:
    cfg, st = acc.config, dict(acc.state)
    if config_hash(cfg) != acc.config_hash or strategy_version(cfg["strategy"]) != acc.version:
        acc.status = "stopped"
        await save(db, acc)
        await event(db, acc.id, "error", {"reason": "configuration or strategy code changed after start: test stopped (no silent edits)"})
        return
    if acc.position:
        d = acc.position["dir"]
        if await protective_check(db, mkt, acc):
            st["blocked"] = d   # like the research simulator: re-entry on this side needs a fresh signal
    tf_ms = TF_SECONDS[cfg["tf"]] * 1000
    if now_ms() < st["last_bar_ts"] + 2 * tf_ms + 5000:
        await _equity_point(db, mkt, acc, st)
        acc.state = st
        await save(db, acc)
        return
    for sym in {cfg["symbol"], "BTC/USDT"} if cfg["strategy"] in strategies.NEEDS_REF else {cfg["symbol"]}:
        await mkt.dl.update(sym, cfg["tf"])
    df, sig, stop, tp = signals(cfg, root)
    new = int((df["ts"] > st["last_bar_ts"]).sum())
    if new == 0:
        return
    if new > 1:
        await event(db, acc.id, "missed", {"bars": new - 1, "note": "bars closed while offline; only the latest is acted on"})
    target, prev = int(sig[-1]), int(st.get("last_target", 0))
    st["last_bar_ts"] = int(df["ts"].iat[-1])
    if target != st.get("blocked", 0):
        st["blocked"] = 0
    close = float(df["close"].iat[-1])
    state_now = regime.current(df)
    if target != prev:
        await event(db, acc.id, "signal", {"target": target, "previous": prev, "close": close, "market_state": state_now,
                                          "stop_d": float(stop[-1]), "tp_d": float(tp[-1]) if np.isfinite(tp[-1]) else None})
    pos = acc.position.get("dir", 0) if acc.position else 0
    if pos and target != pos:
        await close_position(db, mkt, acc, f"strategy target {target:+d} != position {pos:+d}", MAX_SLIP_BPS * 2)
    fresh = target != 0 and target != prev
    if not acc.position and target != 0 and target != st.get("blocked", 0):
        decided = now_ms()
        book = await mkt.book(cfg["symbol"], cfg["market"])
        mid = (book["bids"][0][0] + book["asks"][0][0]) / 2
        qty = acc.cash * 0.995 / (mid * (1 + MAX_SLIP_BPS / 1e4))
        reason = (f"forward test #{cfg['experiment_id']} {cfg['strategy']}: target {target:+d} on bar close {close:g}, "
                  f"state {state_now}; params frozen {acc.config_hash[:12]}")
        ok, msg = await open_position(db, mkt, acc, symbol=cfg["symbol"], market=cfg["market"], direction=target, qty=qty,
                                      stop_d=float(stop[-1]), tp_d=float(tp[-1]) if np.isfinite(tp[-1]) else None,
                                      reason=reason, max_slip_bps=MAX_SLIP_BPS, decided_ms=decided, source=acc.name)
        if fresh:
            cost = 2 * E.costs_for(cfg["symbol"], cfg["market"]).per_side()
            await predictions.record(db, source=acc.name, account_id=acc.id, symbol=cfg["symbol"], direction=target, price=close,
                                     prob=cfg["prob"], traded=ok, reason=msg, cost_rt=cost)
            if on_signal:
                await on_signal(acc, target, close, msg)
    elif fresh:
        await predictions.record(db, source=acc.name, account_id=acc.id, symbol=cfg["symbol"], direction=target, price=close,
                                 prob=cfg["prob"], traded=False, reason="not entered: position already open or re-entry blocked after a stop/target exit",
                                 cost_rt=2 * E.costs_for(cfg["symbol"], cfg["market"]).per_side())
    st["last_target"] = target
    acc.state = st
    await save(db, acc)
    await evaluate(db, acc)


async def _equity_point(db, mkt, acc, st) -> None:
    if now_ms() - st.get("last_equity_ms", 0) < 600_000:
        return
    mark = None
    if acc.position:
        b = await mkt.book(acc.position["symbol"], acc.position["market"])
        mark = (b["bids"][0][0] + b["asks"][0][0]) / 2
    st["last_equity_ms"] = now_ms()
    await event(db, acc.id, "equity", {"equity": equity(acc, mark), "cash": acc.cash, "in_position": bool(acc.position)})


def verdict(rets: np.ndarray, fees_frac: np.ndarray, slip_frac: np.ndarray) -> dict:
    """The same acceptance thresholds as research/engine.py, applied to forward trades only."""
    n = len(rets)
    out = {"trades": n, "checks": {}, "reasons": []}
    if n == 0:
        out["reasons"].append(f"0 / {E.MIN_OOS_TRADES} forward trades")
        return out
    wins, losses = rets[rets > 0], rets[rets <= 0]
    pf = float(wins.sum() / -losses.sum()) if losses.sum() < 0 else float("inf")
    total = float(np.prod(1 + rets) - 1)
    b = stats.bootstrap_mean(rets)
    stress = rets - fees_frac * (E.STRESS_FEE_MULT - 1) - slip_frac * (E.STRESS_SLIP_MULT - 1)
    mc = stats.monte_carlo(rets) if n >= 5 else {}
    out["checks"] = {"total_return": total, "profit_factor": pf, "win_rate": float(len(wins) / n), "mean": float(rets.mean()),
                     "bootstrap": b, "stress_total": float(np.prod(1 + stress) - 1), "mc_dd_p95": mc.get("dd_p95")}
    if n < E.MIN_OOS_TRADES:
        out["reasons"].append(f"only {n} / {E.MIN_OOS_TRADES} forward trades")
    if total <= 0:
        out["reasons"].append(f"forward return {total:+.2%}")
    if pf < E.MIN_PF:
        out["reasons"].append(f"forward PF {pf:.2f} < {E.MIN_PF}")
    if not (b["lo"] > 0):
        out["reasons"].append("bootstrap 95% CI of the mean trade includes 0" if n >= 5 else "too few trades for a CI")
    if out["checks"]["stress_total"] <= 0:
        out["reasons"].append("loses under fee x1.5 / slippage x2")
    if mc and mc["dd_p95"] > E.MAX_MC_DD_P95:
        out["reasons"].append(f"Monte Carlo p95 drawdown {mc['dd_p95']:.0%} > {E.MAX_MC_DD_P95:.0%}")
    return out


async def evaluate(db, acc: VirtualAccount) -> dict:
    async with db.session() as s:
        trades = (await s.execute(select(VirtualTrade).where(VirtualTrade.account_id == acc.id, VirtualTrade.exit_ts.is_not(None))
                                  .order_by(VirtualTrade.id))).scalars().all()
    rets = np.array([t.detail.get("ret", 0.0) for t in trades])
    notional = np.array([t.entry_price * t.qty for t in trades]) if trades else np.array([])
    fees = np.array([t.fees for t in trades]) / notional if trades else np.array([])
    slip = np.array([t.slippage_cost for t in trades]) / notional if trades else np.array([])
    v = verdict(rets, fees, slip)
    days = (time.time() - acc.started_at.timestamp()) / 86400
    res = acc.config.get("research", {}).get("oos") or {}
    v |= {"days": days, "equity": acc.cash, "fees_paid": float(sum(t.fees for t in trades)),
          "slippage_paid": float(sum(t.slippage_cost for t in trades)),
          "funding_paid": float(sum(t.detail.get("funding", 0.0) for t in trades)),
          "avg_latency_ms": float(np.mean([t.detail["open_fill"]["latency_ms"] for t in trades])) if trades else None,
          "research_oos_mean_trade": (res.get("expectancy")), "research_oos_trades": res.get("trades"),
          "status_note": "forward evidence only; the experiment stays rejected until the user reviews it"}
    if len(rets) >= FAIL_FAST_TRADES and v["checks"]["bootstrap"]["hi"] < 0:
        acc.status = "failed"
        v["reasons"].append(f"failed fast: mean trade significantly negative after {len(rets)} trades")
    elif not v["reasons"]:
        v["eligible_for_review"] = True
    acc.stats = v
    await save(db, acc)
    return v


async def review(db) -> None:
    """Holm correction across ALL forward tests: a forward 'pass' must survive the number of candidates tried."""
    async with db.session() as s:
        accs = list((await s.execute(select(VirtualAccount).where(VirtualAccount.kind == "forward"))).scalars())
    ps = [((a.stats or {}).get("checks", {}).get("bootstrap") or {}).get("p", 1.0) for a in accs]
    if not accs:
        return
    keep = stats.holm(ps)
    for a, ok in zip(accs, keep):
        if (a.stats or {}).get("eligible_for_review") and not ok:
            a.stats = {**a.stats, "eligible_for_review": False,
                       "reasons": [*a.stats["reasons"], f"not significant after Holm over {len(accs)} forward tests"]}
            await save(db, a)
