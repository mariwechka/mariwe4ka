from __future__ import annotations

import math

import numpy as np
import pandas as pd

from core.types import TF_SECONDS


def _streaks(pnls: list[float]) -> tuple[int, int]:
    best_w = best_l = w = l = 0
    for p in pnls:
        if p > 0:
            w, l = w + 1, 0
        else:
            l, w = l + 1, 0
        best_w, best_l = max(best_w, w), max(best_l, l)
    return best_w, best_l


def compute(equity: pd.Series, trades: list[dict], timeframe: str, initial: float) -> dict:
    pnls = [t["pnl"] for t in trades]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    rets = equity.pct_change().dropna()
    per_year = 365 * 86400 / TF_SECONDS[timeframe]
    sd = rets.std()
    downside = rets[rets < 0]
    dd = equity / equity.cummax() - 1
    final = float(equity.iloc[-1]) if len(equity) else initial
    gross_win, gross_loss = sum(wins), -sum(losses)
    mw, ml = _streaks(pnls)
    m = {
        "initial_balance": initial,
        "final_equity": round(final, 2),
        "net_profit": round(final - initial, 2),
        "total_return": round(final / initial - 1, 6),
        "trades": len(trades),
        "win_rate": round(len(wins) / len(trades), 4) if trades else 0.0,
        "profit_factor": round(gross_win / gross_loss, 4) if gross_loss > 0 else (math.inf if gross_win > 0 else 0.0),
        "expectancy": round(float(np.mean(pnls)), 4) if pnls else 0.0,
        "avg_win": round(float(np.mean(wins)), 4) if wins else 0.0,
        "avg_loss": round(float(np.mean(losses)), 4) if losses else 0.0,
        "sharpe": round(float(rets.mean() / sd * math.sqrt(per_year)), 4) if sd and sd > 0 else 0.0,
        "sortino": round(float(rets.mean() / downside.std() * math.sqrt(per_year)), 4) if len(downside) > 1 and downside.std() > 0 else 0.0,
        "max_drawdown": round(float(-dd.min()), 6) if len(dd) else 0.0,
        "max_consecutive_wins": mw,
        "max_consecutive_losses": ml,
        "fees_paid": round(sum(t.get("fees", 0.0) for t in trades), 4),
        "funding_paid": round(sum(t.get("funding", 0.0) for t in trades), 4),
    }
    m["warnings"] = assess(m)
    return m


def assess(m: dict) -> list[str]:
    """Plain-language caveats. A high win rate alone never makes a strategy 'good'."""
    w = []
    if m["trades"] < 30:
        w.append(f"only {m['trades']} trades: statistically insignificant")
    if m["net_profit"] <= 0:
        w.append("strategy LOST money after costs")
    if m["win_rate"] >= 0.6 and (m["profit_factor"] < 1 or m["expectancy"] <= 0):
        w.append("high win rate but negative expectancy: small wins, large losses")
    if m["max_drawdown"] > 0.2:
        w.append(f"drawdown {m['max_drawdown']:.0%} exceeds 20%")
    if m["sharpe"] < 0.5:
        w.append(f"Sharpe {m['sharpe']:.2f} is weak")
    return w
