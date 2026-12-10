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
