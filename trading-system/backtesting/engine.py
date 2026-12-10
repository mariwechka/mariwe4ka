"""Bar-by-bar backtester that runs the *same* strategies, decision engine and risk engine
as live trading.

Realism:
* a decision made on the close of bar t executes at the open of bar t+latency;
* fills pay half the spread, fixed slippage and a volatility-proportional slippage, plus taker fee;
* fill size is capped at `participation` x bar volume (partial fills, remainder cancelled);
* stops fill at the stop or at the open if the bar gapped through it; when stop and target are both
  touched in one bar the stop is assumed first;
* funding is charged every 8h on open perpetual positions;
* higher timeframes are resampled from the base data and only *completed* higher bars are visible.
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field, asdict, replace
from typing import Any

import numpy as np
import pandas as pd

from core.types import TF_SECONDS, Action, Decision, Direction, MarketInfo, MarketSnapshot, Position, Signal
from decision_engine.engine import DataQuality, DecisionConfig, DecisionEngine
from indicators import patterns
from indicators.ta import compute_all
from risk_management.engine import RiskEngine, RiskLimits
from strategies.base import Strategy, StrategyContext
from strategies.library import build
from . import metrics as M


@dataclass
class BacktestConfig:
    symbol: str = "BTC/USDT"
    timeframe: str = "15m"
    higher_timeframes: list[str] = field(default_factory=lambda: ["1h", "4h"])
    initial_balance: float = 10_000.0
    fee: float = 0.001
    spread_bps: float = 2.0
    slippage_bps: float = 3.0
    vol_slippage: float = 0.05       # extra slippage = k * (bar range / price)
    latency_bars: int = 1
    participation: float = 0.05
    funding_rate_8h: float = 0.0001
    allow_short: bool = False
    warmup: int = 220
    trade_from: str | None = None    # ISO timestamp: bars before only warm indicators up
    strategies: dict[str, dict] = field(default_factory=dict)
    decision: dict[str, Any] = field(default_factory=dict)
    risk: dict[str, Any] = field(default_factory=dict)


class RandomStrategy(Strategy):
    """Baseline: random direction with ATR stops. A real strategy should beat it."""
    name = "random_baseline"
    regime_fit = {}

    def __init__(self, seed: int = 7, p: float = 0.05) -> None:
        super().__init__()
        self.rng, self.p = random.Random(seed), p

    def applicability(self, regime) -> float:
        return 1.0

    def evaluate(self, ctx: StrategyContext) -> Signal:
        if ctx.df["atr"].isna().iloc[-1] or self.rng.random() > self.p:
            return self.flat(ctx, "random: no trade")
        return self.directional(ctx, Direction.LONG if self.rng.random() < 0.5 else Direction.SHORT, 1.0, ["random"])


def _resample(df: pd.DataFrame, tf: str) -> pd.DataFrame:
    rule = {"m": "min", "h": "h", "d": "D"}[tf[-1]]
    r = df.resample(f"{tf[:-1]}{rule}", label="left", closed="left").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}).dropna()
    r["ts"] = (r.index.asi8 // 1_000_000).astype("int64")
    return r


class Backtester:
    def __init__(self, cfg: BacktestConfig, strategies: list[Strategy] | None = None) -> None:
        self.cfg = cfg
        self.strategies = strategies if strategies is not None else build(cfg.strategies)
        self.decider = DecisionEngine(DecisionConfig(**cfg.decision))
        self.info = MarketInfo(cfg.symbol, 0.0, 0.0, 0.0, 0.0, cfg.allow_short, cfg.fee, cfg.fee)

    def run(self, raw: pd.DataFrame) -> dict:
        c = self.cfg
        risk = RiskEngine(RiskLimits(**c.risk), hard_max_leverage=max(1.0, c.risk.get("max_leverage", 1.0)),
                          hard_max_risk=max(0.05, c.risk.get("max_risk_per_trade", 0.01)))
        base = compute_all(raw)
        base_step = TF_SECONDS[c.timeframe] * 1000
        highs = {}
        for tf in c.higher_timeframes:
            if TF_SECONDS[tf] > TF_SECONDS[c.timeframe]:
                h = compute_all(_resample(raw, tf))
                h["avail"] = h["ts"] + TF_SECONDS[tf] * 1000   # close time: visible from then on
                highs[tf] = h
        o, hi, lo, cl, vol = (base[k].to_numpy() for k in ("open", "high", "low", "close", "volume"))
        ts = base["ts"].to_numpy()
        trade_from = pd.Timestamp(c.trade_from).value // 1_000_000 if c.trade_from else 0
        start = max(c.warmup, int(np.searchsorted(ts, trade_from)))

        cash = c.initial_balance
        pos: Position | None = None
        pos_meta: dict = {}
        pending: tuple[int, Decision, float] | None = None   # (exec_bar, decision, qty)
        trades: list[dict] = []
        eq_idx, eq_val = [], []
        decisions = {"LONG": 0, "SHORT": 0, "HOLD": 0, "CLOSE": 0}
        last_funding = ts[start] // (8 * 3600_000) if start < len(ts) else 0

        def fill_price(px: float, buy: bool, i: int) -> float:
            slip = c.spread_bps / 2 + c.slippage_bps + c.vol_slippage * (hi[i] - lo[i]) / cl[i] * 1e4
            return px * (1 + slip / 1e4) if buy else px * (1 - slip / 1e4)

        def close_pos(i: int, px: float, why: str) -> None:
            nonlocal cash, pos
            buy = pos.direction == Direction.SHORT
            fp = fill_price(px, buy, i) if why != "take_profit" else px   # target fills as a resting limit
            fee = abs(pos.qty * fp) * c.fee
            sign = 1 if pos.direction == Direction.LONG else -1
            gross = sign * (fp - pos.entry_price) * pos.qty
            cash += gross - fee
            trades.append({"symbol": c.symbol, "direction": str(pos.direction), "entry_time": str(pd.Timestamp(pos.opened_at, unit="ms", tz="UTC")),
                           "exit_time": str(base.index[i]), "entry": float(pos.entry_price), "exit": float(fp), "qty": float(pos.qty),
                           "pnl": float(gross - fee - pos.fees - pos_meta.get("funding", 0.0)),   # net of both fees and funding
                           "fees": float(pos.fees + fee), "funding": float(pos_meta.get("funding", 0.0)), "reason": why,
                           "strategy": pos.strategy, "partial_entry": bool(pos_meta.get("partial", False))})
            pos = None

        for i in range(start, len(base)):
            # 1. execute pending entry at this bar's open
            if pending and pending[0] == i and pos is None:
                _, d, qty = pending
                buy = d.action == Action.LONG
                px = fill_price(o[i], buy, i)
                max_q = c.participation * vol[i]
                fq = min(qty, max_q)
                if fq > 0:
                    fee = fq * px * c.fee
                    cash -= fee
                    shift = px - (d.entry or px)
                    pos = Position(c.symbol, Direction.LONG if buy else Direction.SHORT, fq, px,
                                   d.stop_loss + shift, d.take_profit + shift, d.trail_distance, int(ts[i]), fee, strategy=d.strategy)
                    pos_meta = {"partial": fq < qty, "funding": 0.0}
                pending = None
            # 2. protective exits inside the bar
            if pos is not None:
                hit = RiskEngine.exit_reason(pos, hi[i], lo[i])
                if hit:
                    why, level = hit
                    gap_through = (pos.direction == Direction.LONG and o[i] < level and why == "stop_loss") or \
                                  (pos.direction == Direction.SHORT and o[i] > level and why == "stop_loss")
                    close_pos(i, o[i] if gap_through else level, why)
            # 3. funding on perpetual shorts/longs
            fk = ts[i] // (8 * 3600_000)
            if fk != last_funding:
                last_funding = fk
                if pos is not None and c.allow_short:
                    f = pos.notional(cl[i]) * c.funding_rate_8h * (1 if pos.direction == Direction.LONG else -1)
                    cash -= f
                    pos_meta["funding"] = pos_meta.get("funding", 0.0) + f
            # 4. mark to market
            equity = cash + (pos.unrealized(cl[i]) if pos else 0.0)
            eq_idx.append(base.index[i])
            eq_val.append(float(equity))
            risk.on_equity(equity, base.index[i].to_pydatetime())
            # 5. decide on the close
            if pos is not None:
                ns = risk.update_trailing(pos, cl[i])
                pos.stop_loss = ns
            if i + c.latency_bars >= len(base) or pending:
                continue
            frames = {c.timeframe: base.iloc[max(0, i - 400):i + 1]}
            close_time = ts[i] + base_step
            for tf, h in highs.items():
                k = int(np.searchsorted(h["avail"].to_numpy(), close_time, side="right"))
                frames[tf] = h.iloc[max(0, k - 300):k]
            df = frames[c.timeframe]
            regime = patterns.detect_regime(df)
            snap = MarketSnapshot(c.symbol, int(close_time), cl[i] * (1 - c.spread_bps / 2e4), cl[i] * (1 + c.spread_bps / 2e4),
                                  cl[i], vol[i] * cl[i], vol[i] * cl[i])
            ctx = StrategyContext(c.symbol, c.timeframe, frames, regime, snap)
            sigs = [s.evaluate(ctx) for s in self.strategies]
            d = self.decider.decide(c.symbol, sigs, self.strategies, regime, DataQuality(True), self.info, snap, pos)
            decisions[str(d.action)] += 1
            if d.action == Action.CLOSE and pos is not None:
                pending_close_px = o[i + c.latency_bars]
                close_pos(i + c.latency_bars, pending_close_px, "signal_close")
            elif d.action in (Action.LONG, Action.SHORT):
                v = risk.evaluate(d, equity, cash if not c.allow_short else equity, [], snap, self.info, now_ms=int(close_time))
                if v.approved:
                    pending = (i + c.latency_bars, d, v.qty)

        if pos is not None:
            close_pos(len(base) - 1, cl[-1], "end_of_data")
            eq_val[-1] = cash
        equity = pd.Series(eq_val, index=eq_idx, dtype=float)
        res = M.compute(equity, trades, c.timeframe, c.initial_balance)
        return {"config": asdict(c), "metrics": res, "trades": trades, "decisions": decisions,
                "risk_events": risk.state.events, "breaker": risk.state.breaker_reason or None,
                "equity": [{"t": str(t), "v": round(v, 2)} for t, v in zip(equity.index[::max(1, len(equity) // 500)],
                                                                         equity.to_numpy()[::max(1, len(equity) // 500)])],
                "period": [str(base.index[start]) if start < len(base) else None, str(base.index[-1])]}


# --- baselines -----------------------------------------------------------------------
def buy_and_hold(raw: pd.DataFrame, cfg: BacktestConfig) -> dict:
    df = raw.iloc[cfg.warmup:]
    if cfg.trade_from:
        df = df[df.index >= pd.Timestamp(cfg.trade_from)]
    entry = df["open"].iloc[0] * (1 + (cfg.spread_bps / 2 + cfg.slippage_bps) / 1e4)
    qty = cfg.initial_balance / (entry * (1 + cfg.fee))
    eq = cfg.initial_balance - qty * entry * (1 + cfg.fee) + qty * df["close"]
    final_fee = qty * df["close"].iloc[-1] * cfg.fee
    eq.iloc[-1] -= final_fee
    pnl = float(eq.iloc[-1] - cfg.initial_balance)
    return M.compute(eq, [{"pnl": pnl, "fees": qty * entry * cfg.fee + final_fee}], cfg.timeframe, cfg.initial_balance)


def run_with_baselines(raw: pd.DataFrame, cfg: BacktestConfig) -> dict:
    main = Backtester(cfg).run(raw)
    single = replace(cfg, decision={**cfg.decision, "min_agree": 1})   # one-strategy baselines need no consensus
    rnd = Backtester(single, [RandomStrategy()]).run(raw)
    from strategies.library import TrendFollowing
    trend_only = Backtester(single, [TrendFollowing()]).run(raw)
    base = {"buy_and_hold": buy_and_hold(raw, cfg), "random_entries": rnd["metrics"], "trend_only": trend_only["metrics"]}
    beats = {k: main["metrics"]["total_return"] > v["total_return"] for k, v in base.items()}
    main["baselines"] = base
    main["beats_baselines"] = beats
    if not all(beats.values()):
        main["metrics"]["warnings"].append("does not beat: " + ", ".join(k for k, b in beats.items() if not b))
    return main


# --- walk-forward ------------------------------------------------------------------------
def walk_forward(raw: pd.DataFrame, cfg: BacktestConfig, folds: int = 4, grid: tuple[float, ...] = (0.2, 0.3, 0.4)) -> dict:
    """Rolling: pick min_score on the in-sample window by Sharpe, then trade the next
    out-of-sample window with it. Only out-of-sample results count."""
    n = len(raw)
    seg = (n - cfg.warmup) // (folds + 1)
    out = []
    for k in range(folds):
        is_start, is_end = k * seg, cfg.warmup + (k + 1) * seg
        oos_end = min(n, is_end + seg)
        ins = raw.iloc[is_start:is_end]
        best, best_sharpe = grid[0], -1e9
        for g in grid:
            r = Backtester(replace(cfg, decision={**cfg.decision, "min_score": g})).run(ins)
            if r["metrics"]["trades"] >= 3 and r["metrics"]["sharpe"] > best_sharpe:
                best, best_sharpe = g, r["metrics"]["sharpe"]
        oos_cfg = replace(cfg, decision={**cfg.decision, "min_score": best}, trade_from=str(raw.index[is_end]))
        r = Backtester(oos_cfg).run(raw.iloc[max(0, is_end - cfg.warmup - 50):oos_end])
        out.append({"fold": k + 1, "in_sample": [str(ins.index[0]), str(ins.index[-1])],
                    "out_of_sample": [str(raw.index[is_end]), str(raw.index[oos_end - 1])],
                    "chosen_min_score": best, "in_sample_sharpe": best_sharpe, "oos": r["metrics"]})
    tot = [f["oos"]["total_return"] for f in out]
    return {"folds": out, "oos_mean_return": float(np.mean(tot)) if tot else 0.0,
            "oos_positive_folds": sum(1 for t in tot if t > 0), "n_folds": len(out)}


# --- stress tests -----------------------------------------------------------------------
def stress(raw: pd.DataFrame, cfg: BacktestConfig) -> dict:
    crash = raw.copy()
    mid = len(crash) // 2
    for col in ("open", "high", "low", "close"):
        crash.iloc[mid:, crash.columns.get_loc(col)] *= 0.85        # 15% gap down
    scenarios = {
        "base": (cfg, raw),
        "fees_x2": (replace(cfg, fee=cfg.fee * 2), raw),
        "slippage_x3": (replace(cfg, slippage_bps=cfg.slippage_bps * 3, vol_slippage=cfg.vol_slippage * 3), raw),
        "latency_3_bars": (replace(cfg, latency_bars=3), raw),
        "low_liquidity": (replace(cfg, participation=cfg.participation / 10), raw),
        "crash_15pct_gap": (cfg, crash),
    }
    return {k: Backtester(c).run(d)["metrics"] for k, (c, d) in scenarios.items()}
