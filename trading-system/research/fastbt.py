"""Fast bar-level simulator for strategy research (numba).

Execution model, kept conservative and consistent with backtesting/engine.py:
* the signal is computed on the close of bar i; the order fills at the OPEN of bar i+1;
* every fill pays `cost_side` (taker fee + half spread + slippage, as a fraction of price);
* stop-loss / take-profit are checked intrabar from the fill bar on; if both are touched in the
  same bar the stop is assumed first; a gap through the stop fills at the open;
* perpetual funding is charged to BOTH sides (`funding_per_bar`), never credited;
* 100 % of equity per position, no leverage, no pyramiding.
The detailed event backtester (partial fills, latency, liquidity caps) stays in backtesting/engine.py;
this one exists so thousands of configurations can be evaluated.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd
from numba import njit

from core.types import TF_SECONDS


@njit(cache=True)
def _simulate(o, h, l, c, sig, stop_d, tp_d, max_hold, cost, funding):
    n = len(c)
    bar_ret = np.zeros(n)
    t_entry = np.empty(n, np.int64)
    t_exit = np.empty(n, np.int64)
    t_dir = np.empty(n, np.int64)
    t_ret = np.empty(n)
    nt = 0
    pos = 0
    entry_i = 0
    stop = np.nan
    tp = np.nan
    eq_in = 1.0  # equity multiplier accumulated inside the current trade
    blocked = 0  # after a stop/target/time exit, re-entering the same side needs a fresh signal
    for i in range(1, n):
        want = sig[i - 1]
        if want != blocked:
            blocked = 0
        r = 0.0
        # 1) act at the open of bar i on the previous bar's signal
        if pos != 0 and (want != pos or (max_hold > 0 and i - entry_i >= max_hold)):
            if want == pos:
                blocked = pos
            r += pos * (o[i] / c[i - 1] - 1.0) - cost
            eq_in *= 1.0 + pos * (o[i] / c[i - 1] - 1.0) - cost
            t_entry[nt] = entry_i
            t_exit[nt] = i
            t_dir[nt] = pos
            t_ret[nt] = eq_in - 1.0
            nt += 1
            pos = 0
            ref = o[i]
            entered_now = False
        else:
            ref = c[i - 1]
            entered_now = False
        if pos == 0 and want != 0 and want != blocked:
            pos = want
            entry_i = i
            px = o[i]
            stop = px - pos * stop_d[i - 1] if stop_d[i - 1] == stop_d[i - 1] else np.nan
            tp = px + pos * tp_d[i - 1] if tp_d[i - 1] == tp_d[i - 1] else np.nan
            r -= cost
            eq_in = 1.0 - cost
            ref = px
            entered_now = True
        if pos == 0:
            bar_ret[i] = r
            continue
        # 2) intrabar protective exits (stop first)
        exit_px = np.nan
        if stop == stop:
            if pos == 1 and l[i] <= stop:
                exit_px = min(stop, o[i]) if not entered_now else stop
            elif pos == -1 and h[i] >= stop:
                exit_px = max(stop, o[i]) if not entered_now else stop
        if exit_px != exit_px and tp == tp:
            if pos == 1 and h[i] >= tp:
                exit_px = tp
            elif pos == -1 and l[i] <= tp:
                exit_px = tp
        if exit_px == exit_px:
            g = pos * (exit_px / ref - 1.0) - cost - funding
            r += g
            eq_in *= 1.0 + g
            t_entry[nt] = entry_i
            t_exit[nt] = i
            t_dir[nt] = pos
            t_ret[nt] = eq_in - 1.0
            nt += 1
            blocked = pos
            pos = 0
        else:
            g = pos * (c[i] / ref - 1.0) - funding
            r += g
            eq_in *= 1.0 + g
        bar_ret[i] = r
    return bar_ret, t_entry[:nt], t_exit[:nt], t_dir[:nt], t_ret[:nt]


@dataclass
class Costs:
    fee: float = 0.0005          # OKX swap taker, regular tier
    spread_bps: float = 1.0      # full spread; half is paid per side
    slippage_bps: float = 2.0
    funding_8h: float = 0.0001   # 0.01 % per 8 h, charged to every open position

    def per_side(self) -> float:
        return self.fee + (self.spread_bps / 2 + self.slippage_bps) / 1e4

    def scaled(self, fee_mult: float = 1.0, slip_mult: float = 1.0) -> "Costs":
        return Costs(self.fee * fee_mult, self.spread_bps * slip_mult, self.slippage_bps * slip_mult, self.funding_8h)


@dataclass
class Result:
    bar_ret: np.ndarray
    ts: np.ndarray
    trades: pd.DataFrame
    tf: str
    metrics: dict = field(default_factory=dict)


def simulate(df: pd.DataFrame, sig: np.ndarray, stop_d: np.ndarray, tp_d: np.ndarray, tf: str,
             costs: Costs, max_hold: int = 0) -> Result:
    funding = costs.funding_8h * TF_SECONDS[tf] / 28800
    sig = np.nan_to_num(np.asarray(sig, dtype=np.float64)).astype(np.int64)
    br, te, tx, td, tr = _simulate(df["open"].to_numpy(float), df["high"].to_numpy(float), df["low"].to_numpy(float),
                                   df["close"].to_numpy(float), sig, np.asarray(stop_d, float), np.asarray(tp_d, float),
                                   int(max_hold), costs.per_side(), funding)
    ts = df["ts"].to_numpy()
    trades = pd.DataFrame({"entry_i": te, "exit_i": tx, "dir": td, "ret": tr, "entry_ts": ts[te], "exit_ts": ts[tx]})
    res = Result(br, ts, trades, tf)
    res.metrics = metrics(res)
    return res


def daily_returns(bar_ret: np.ndarray, ts: np.ndarray) -> pd.Series:
    s = pd.Series(np.log1p(bar_ret), index=pd.to_datetime(ts, unit="ms", utc=True))
    return np.expm1(s.resample("1D").sum())


def metrics(res: Result) -> dict:
    tr = res.trades["ret"].to_numpy()
    d = daily_returns(res.bar_ret, res.ts)
    eq = np.cumprod(1 + res.bar_ret)
    peak = np.maximum.accumulate(eq)
    sd = d.std(ddof=1) if len(d) > 2 else 0.0
    neg = d[d < 0]
    wins, losses = tr[tr > 0], tr[tr <= 0]
    days = max(len(d), 1)
    total = float(eq[-1] - 1) if len(eq) else 0.0
    return {
        "trades": int(len(tr)),
        "total_return": total,
        "cagr": float((1 + total) ** (365 / days) - 1) if total > -1 else -1.0,
        "sharpe": float(d.mean() / sd * np.sqrt(365)) if sd > 0 else 0.0,
        "sortino": float(d.mean() / neg.std(ddof=1) * np.sqrt(365)) if len(neg) > 2 and neg.std(ddof=1) > 0 else 0.0,
        "max_drawdown": float((1 - eq / peak).max()) if len(eq) else 0.0,
        "profit_factor": float(wins.sum() / -losses.sum()) if len(losses) and losses.sum() < 0 else (float("inf") if len(wins) else 0.0),
        "win_rate": float(len(wins) / len(tr)) if len(tr) else 0.0,
        "expectancy": float(tr.mean()) if len(tr) else 0.0,
        "avg_win": float(wins.mean()) if len(wins) else 0.0,
        "avg_loss": float(losses.mean()) if len(losses) else 0.0,
        "exposure": float((res.bar_ret != 0).mean()),
        "days": int(days),
    }
