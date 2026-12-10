"""Small Capital Challenge feasibility: $10 start, $100 target, 1/3/7/14/30 days, no top-ups.

1. Exchange constraints from OKX public instrument data (minimum size, lot step, contract value) at current prices.
2. Monte Carlo of the challenge under the system's real risk rules (risk per trade capped by HARD_MAX_RISK_PER_TRADE,
   no leverage, fees, minimum order size) for a zero-edge strategy and for hypothetical positive edges.
Nothing here places orders.
"""
from __future__ import annotations

import asyncio

import numpy as np

from research.data import Downloader

# OKX regular-user (Lv1) fee schedule; verify the account's own rate with GET /api/v5/account/trade-fee (needs keys)
FEES = {"SPOT": {"maker": 0.0008, "taker": 0.0010}, "SWAP": {"maker": 0.0002, "taker": 0.0005}}


async def constraints(symbols: list[str], balance: float = 10.0) -> list[dict]:
    dl = Downloader(".")
    try:
        spot = {i["instId"]: i for i in await dl.instruments("SPOT")}
        swap = {i["instId"]: i for i in await dl.instruments("SWAP")}
        px = {t["instId"]: float(t["last"]) for t in await dl.tickers("SPOT")}
    finally:
        await dl.close()
    out = []
    for s in symbols:
        base = s.replace("/", "-")
        p = px.get(base)
        if not p:
            continue
        i = spot.get(base)
        if i:
            min_notional = float(i["minSz"]) * p
            out.append({"symbol": s, "market": "spot", "price": p, "min_size": float(i["minSz"]), "lot": float(i["lotSz"]),
                        "min_notional_usd": min_notional, "taker_fee": FEES["SPOT"]["taker"],
                        "round_trip_fee_on_min_usd": 2 * min_notional * FEES["SPOT"]["taker"],
                        "tradable_with_balance": min_notional <= balance, "shorts": False})
        w = swap.get(base + "-SWAP")
        if w:
            ct = float(w["ctVal"]) * float(w.get("ctMult") or 1)
            min_notional = float(w["minSz"]) * ct * p
            out.append({"symbol": s, "market": "swap", "price": p, "min_size": float(w["minSz"]), "lot": float(w["lotSz"]),
                        "contract_value": ct, "min_notional_usd": min_notional, "taker_fee": FEES["SWAP"]["taker"],
                        "round_trip_fee_on_min_usd": 2 * min_notional * FEES["SWAP"]["taker"],
                        # without leverage the whole position must be covered by equity
                        "tradable_with_balance": min_notional <= balance, "shorts": True})
    return out


def simulate(days: int, trades_per_day: float, risk: float, win_p: float, payoff: float, stop_pct: float = 0.01,
             fee: float = 0.0005, slip: float = 0.0003, min_notional: float = 1.0, start: float = 10.0, target: float = 100.0,
             n: int = 20000, seed: int = 0, max_frac: float = 1.0) -> dict:
    """Each trade risks `risk` x equity at a stop `stop_pct` away (position = risk/stop_pct of equity, capped at 100 %:
    no leverage). Wins pay `payoff` R. Fees+slippage on both sides of the notional. Stops when the target is hit,
    or when the position needed is below the exchange minimum (account can no longer trade)."""
    rng = np.random.default_rng(seed)
    k = int(round(days * trades_per_day))
    eq = np.full(n, start)
    hit = np.zeros(n, bool)
    stuck = np.zeros(n, bool)
    frac = min(max_frac, risk / stop_pct)  # max_frac 1 = no leverage (the system's default and hard cap)
    for _ in range(k):
        live = ~hit & ~stuck
        notional = eq * frac
        stuck |= live & (notional < min_notional)
        live &= ~stuck
        win = rng.random(n) < win_p
        stuck |= live & (eq <= 0)
        move = np.where(win, payoff * stop_pct, -stop_pct)
        eq = np.where(live, eq + notional * move - 2 * notional * (fee + slip), eq)
        hit |= eq >= target
    return {"days": days, "trades": k, "risk_per_trade": risk, "stop_pct": stop_pct, "leverage": max(1.0, frac), "win_p": win_p, "payoff_R": payoff,
            "expectancy_R_before_costs": win_p * payoff - (1 - win_p),
            "p_reach_target": float(hit.mean()), "p_lose_half": float((eq <= start / 2).mean()),
            "p_cannot_trade_anymore": float(stuck.mean()), "median_final": float(np.median(eq)),
            "p05_final": float(np.quantile(eq, 0.05)), "p95_final": float(np.quantile(eq, 0.95))}


def challenge_table(min_notional: float, fee: float, trades_per_day: float = 6.0) -> list[dict]:
    rows = []
    payoff = 2.0
    for edge_r in (0.0, 0.1, 0.3):                  # expectancy in R before costs: none, modest, very optimistic
        wp = (1 + edge_r) / (1 + payoff)
        for risk in (0.005, 0.01, 0.02):              # the system's hard cap is 2 % (HARD_MAX_RISK_PER_TRADE)
            for days in (1, 3, 7, 14, 30):
                rows.append(simulate(days, trades_per_day, risk, wp, payoff, stop_pct=0.02, fee=fee, min_notional=min_notional))
    return rows


def forbidden_illustration(min_notional: float, fee: float, trades_per_day: float = 6.0) -> list[dict]:
    """What it would take: 10x leverage, 20 % of equity at risk per trade. The system FORBIDS this
    (leverage off, risk cap 2 %); shown only to quantify the gamble the target implies."""
    return [simulate(d, trades_per_day, 0.2, (1 + e) / 3, 2.0, stop_pct=0.02, fee=fee, min_notional=min_notional, max_frac=10.0)
            for e in (0.0, 0.3) for d in (7, 30)]


def required_streak(risk: float, payoff: float = 2.0, start: float = 10.0, target: float = 100.0) -> int:
    """Consecutive winning trades needed to go from start to target (before costs)."""
    return int(np.ceil(np.log(target / start) / np.log(1 + risk * payoff)))


if __name__ == "__main__":
    import json
    import sys
    syms = sys.argv[1].split(",") if len(sys.argv) > 1 else ["BTC/USDT", "ETH/USDT", "SOL/USDT", "XRP/USDT", "DOGE/USDT", "NEAR/USDT"]
    c = asyncio.run(constraints(syms))
    print(json.dumps(c, indent=1))
    print(json.dumps({"streak_2pct": required_streak(0.02), "streak_1pct": required_streak(0.01)}))


async def study(symbols: list[str]) -> dict:
    c = await constraints(symbols)
    tradable = [x for x in c if x["tradable_with_balance"]]
    worst_min = max((x["min_notional_usd"] for x in tradable), default=10.0)
    return {"constraints": c, "fees": FEES, "required_win_streak": {"risk_1pct": required_streak(0.01), "risk_2pct": required_streak(0.02)},
            "allowed_risk_table": challenge_table(min(1.0, worst_min), FEES["SWAP"]["taker"]),
            "forbidden_leverage_illustration": forbidden_illustration(min(1.0, worst_min), FEES["SWAP"]["taker"])}


# --- stage 19: reachability of the target from empirical trade distributions ----------------------

THRESHOLDS = (15.0, 25.0, 50.0, 75.0, 100.0)


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    h = z * np.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return (float(max(0.0, (c - h) / d)), float(min(1.0, (c + h) / d)))


def reachability(trade_rets: np.ndarray, trades_per_day: float, frac: float, days: float, dd_limit: float,
                 min_notional: float, start: float = 10.0, target: float = 100.0, n: int = 10000, seed: int = 0) -> dict:
    """Bootstrap paths: Poisson(trades_per_day * days) trades per path, each a resampled historical trade
    return (100 %-equity basis, costs included) scaled by the position share `frac` (no leverage: frac <= 1).
    A path stops trading at the target, when the profile's drawdown limit trips (as the risk engine would),
    or when the position it may take is below the exchange minimum."""
    r = np.asarray(trade_rets, float)
    rng = np.random.default_rng(seed)
    k = rng.poisson(trades_per_day * days, n)
    K = int(max(k.max(), 1))
    draws = r[rng.integers(0, len(r), (n, K))] * frac
    eq = np.full(n, start)
    peak = eq.copy()
    first = {t: np.full(n, -1) for t in THRESHOLDS}
    dd_hit = np.zeros(n, bool)
    stuck = np.zeros(n, bool)
    done = np.zeros(n, bool)
    for j in range(K):
        stuck |= ~done & ~dd_hit & (eq * frac < min_notional)   # the smallest allowed order is below the exchange minimum
        live = (j < k) & ~dd_hit & ~stuck & ~done
        eq = np.where(live, eq * (1 + draws[:, j]), eq)
        peak = np.maximum(peak, eq)
        for t in THRESHOLDS:
            first[t] = np.where((first[t] < 0) & (eq >= t), j, first[t])
        dd_hit |= live & (eq <= peak * (1 - dd_limit))
        done |= eq >= target
    out = {"paths": n, "days": days, "frac": frac, "trades_per_day": trades_per_day, "mean_trades": float(k.mean()),
           "final_p05": float(np.quantile(eq, 0.05)), "final_p50": float(np.median(eq)), "final_p95": float(np.quantile(eq, 0.95)),
           "median_return": float(np.median(eq) / start - 1),
           "p_total_loss": float((eq < 1.0).mean()), "p_cannot_trade": float(stuck.mean()), "p_dd_limit": float(dd_hit.mean()),
           "reach": {}}
    for t in THRESHOLDS:
        hits = int((first[t] >= 0).sum())
        ttt = first[t][first[t] >= 0]
        out["reach"][str(int(t))] = {"p": hits / n, "ci95": wilson(hits, n), "hits": hits,
                                     "median_days": float((np.median(ttt) + 1) / trades_per_day) if hits else None,
                                     # zero hits is not proof of zero probability: rule of three upper bound
                                     "upper95_if_zero": 3 / n if hits == 0 else None}
    return out


def candidate_trades(exp, root: str) -> dict:
    """OOS trades (validation + holdout) of a frozen experiment, re-simulated with its stored params."""
    from research.engine import Experiment
    from research.runner import load_frame
    df = load_frame(root, exp.strategy, exp.symbol, exp.timeframe)
    ex = Experiment(exp.strategy, exp.symbol, exp.timeframe, df, market=exp.market)
    res = ex.run(exp.params)
    lo = ex.split.val[0]
    tr = res.trades[res.trades["entry_i"] >= lo]
    from research.strategies import SPECS, run_spec
    _, stop, _, _ = run_spec(SPECS[exp.strategy], ex.F, exp.params)
    opens = ex.F.df["open"].to_numpy()
    stop_pct = stop[tr["entry_i"].to_numpy() - 1] / opens[tr["entry_i"].to_numpy()]
    days = (ex.F.df["ts"].iat[-1] - ex.F.df["ts"].iat[lo]) / 86400_000
    cost = 2 * ex.costs.per_side()
    return {"rets": tr["ret"].to_numpy(), "stop_pct": float(np.nanmedian(stop_pct)), "per_day": len(tr) / days, "cost_rt": cost}


# NOT a profile and not allowed by the default limits (position cap 25 %): shows how much the cap alone binds
UNCAPPED = {"illustration_no_position_cap": {"risk": 0.02, "max_position_pct": 1.0, "max_drawdown": 0.35}}


def scenario_table(sources: dict[str, dict], profiles: dict[str, dict], n: int = 10000) -> list[dict]:
    """sources: name -> candidate_trades(); profiles: name -> {risk, max_position_pct, max_drawdown}."""
    rows = []
    profiles = {**profiles, **UNCAPPED}
    for sname, s in sources.items():
        gross = s["rets"] + s["cost_rt"]
        variants = {"as_measured": s["rets"], "costs_x0": gross, "costs_x2": s["rets"] - s["cost_rt"],
                    "zero_edge": gross - gross.mean() - s["cost_rt"]}   # same volatility, no edge, real costs
        for vname, r in variants.items():
            for pname, p in profiles.items():
                frac = min(1.0, p["max_position_pct"], p["risk"] / max(s["stop_pct"], 1e-4))
                for h, days in (("24h", 1), ("3d", 3), ("7d", 7), ("14d", 14), ("30d", 30)):
                    rows.append({"source": sname, "variant": vname, "profile": pname, "horizon": h, "min_notional": s["min_notional"],
                                 **reachability(r, s["per_day"], frac, days, p["max_drawdown"], s["min_notional"], n=n)})
    return rows
