"""Accelerated Capital Growth Simulator: Monte Carlo of 10 -> 100 USDT under the stage 39 stake rules.

Event-driven and vectorised over paths. Signals arrive as a Poisson process while no contract is open
(`signals_per_hour` is that arrival rate); each staked or held signal is one event. A 6-hour block shares one
accuracy drawn around the scenario accuracy (regime correlation); the model's stated probability for a signal is
the block accuracy plus calibration noise, and the outcome is drawn with that probability.
"""
import numpy as np

from research.predictive.protocol39 import PROTOCOL
from research.predictive.stake import MIN_STAKE, POLICIES, RISK

MC = PROTOCOL["monte_carlo"]
HORIZONS_H = MC["horizons_hours"]
LEVELS = PROTOCOL["milestones"]


def fractions(policy, p, p_low, payout, capital, peak, dd_stop):
    """Vectorised mirror of stake.raw_fraction (tests keep the two equal)."""
    k = np.maximum(0., (payout * p - (1 - p)) / payout)
    if policy == "fixed_1":
        return np.where(capital > 0, MIN_STAKE / np.maximum(capital, 1e-9), 0.)
    if policy.startswith("proportional_"):
        return np.full_like(p, int(policy[-2:]) / 100)
    if policy == "signal_scaled":
        return .20 * np.clip((p - 1 / (1 + payout)) / .05, 0, 1)
    if policy == "ev_scaled":
        return np.clip(2 * (payout * p - (1 - p)), 0, .20)
    if policy in ("kelly_025", "kelly_05", "kelly_1"):
        return {"kelly_025": .25, "kelly_05": .5, "kelly_1": 1.}[policy] * k
    if policy == "kelly_conservative":
        return .5 * np.maximum(0., (payout * p_low - (1 - p_low)) / payout)
    if policy == "risk_constrained_kelly":
        return k
    if policy == "drawdown_limited":
        return .5 * k * np.maximum(0., 1 - (1 - capital / peak) / dd_stop)
    if policy == "profit_protect":
        floor = np.maximum(10., 10 + .5 * (peak - 10))
        return .5 * k * np.maximum(0., capital - floor) / np.maximum(capital, 1e-9)
    raise KeyError(policy)


def stakes(policy, p, n_eff, payout, capital, peak, risk, min_stake=MIN_STAKE):
    """Vectorised stake.propose (execution assumed admitted): 0 means HOLD."""
    lim = RISK[risk]
    p_low = np.maximum(0., p - 1.645 * np.sqrt(p * (1 - p) / n_eff))
    f = np.minimum(fractions(policy, p, p_low, payout, capital, peak, lim["dd_stop"]), lim["max_stake"])
    if policy == "risk_constrained_kelly":
        f = np.minimum(f, np.maximum(0., capital - peak * (1 - lim["dd_stop"])) / np.maximum(capital, 1e-9))
    s = np.floor(f * capital * 100) / 100
    if policy == "fixed_1":
        s = np.where((s < min_stake) & (lim["max_stake"] * capital >= min_stake), min_stake, s)
    ok = (payout * p - (1 - p) > 0) & (s >= min_stake) & (s < capital) & (1 - capital / peak < lim["dd_stop"])
    return np.where(ok, s, 0.)


def simulate(policy="fixed_1", risk="R2", accuracy=.564, beta=None, signals_per_hour=2.6, expiry_min=6,
             payout=.85, void_rate=MC["void_rate"], flat_rate=MC["flat_rate"], paths=100_000, horizon_h=48,
             n_eff=1000, block_sd=.03, noise_sd=.02, min_stake=MIN_STAKE, seed=39, report_h=None):
    rng = np.random.default_rng(seed)
    lim = RISK[risk]
    horizon = horizon_h * 60.
    blocks = int(horizon // 360) + 1
    base = rng.beta(*beta, paths) if beta else np.full(paths, float(accuracy))
    block_acc = np.clip(base[:, None] + rng.normal(0, block_sd, (paths, blocks)), .01, .99)
    capital, peak = np.full(paths, 10.), np.full(paths, 10.)
    t = np.zeros(paths)
    alive = np.ones(paths, bool)
    status = np.zeros(paths, np.int8)  # 0 running, 1 goal, 2 risk stop, 3 cannot stake
    hit = {lv: np.full(paths, np.inf) for lv in LEVELS}
    lost_most = np.full(paths, np.inf)
    max_dd = np.zeros(paths)
    contracts, staked_total = np.zeros(paths, np.int32), np.zeros(paths)
    last_trade = np.zeros(paths)  # end time of the last staked contract
    report_h = report_h or HORIZONS_H
    cap_at = {h: None for h in report_h if h <= horizon_h}
    cap_at = {h: np.full(paths, np.nan) for h in cap_at}
    idx = np.arange(paths)
    while alive.any():
        a = idx[alive]
        wait = rng.exponential(60. / signals_per_hour, a.size)
        start = t[a] + wait
        blk = np.minimum((start // 360).astype(int), blocks - 1)
        p = np.clip(block_acc[a, blk] + rng.normal(0, noise_sd, a.size), .01, .99)
        s = stakes(policy, p, n_eff, payout, capital[a], peak[a], risk, min_stake)
        trade = s > 0
        end = np.where(trade, start + expiry_min, start)
        for h, arr in cap_at.items():  # capital as it stood when the horizon passed
            crossed = (t[a] <= h * 60) & (end > h * 60)
            arr[a[crossed]] = capital[a[crossed]]
        over = end > horizon
        u = rng.random(a.size)
        void = u < void_rate
        flat = (u >= void_rate) & (u < void_rate + flat_rate)
        win = rng.random(a.size) < p
        delta = np.where(trade & ~over & ~void & ~flat, np.where(win, s * payout, -s), 0.)
        capital[a] += delta
        peak[a] = np.maximum(peak[a], capital[a])
        t[a] = end
        contracts[a] += (trade & ~over).astype(np.int32)
        staked_total[a] += np.where(trade & ~over, s, 0.)
        last_trade[a] = np.where(trade & ~over, end, last_trade[a])
        max_dd[a] = np.maximum(max_dd[a], 1 - capital[a] / peak[a])
        for lv in LEVELS:
            newly = (capital[a] >= lv) & np.isinf(hit[lv][a])
            hit[lv][a[newly]] = t[a[newly]]
        low = (capital[a] <= 5) & np.isinf(lost_most[a])
        lost_most[a[low]] = t[a[low]]
        goal = capital[a] >= 100
        stop = (1 - capital[a] / peak[a]) >= lim["dd_stop"]
        cannot = (capital[a] * lim["max_stake"] < min_stake) | (capital[a] < min_stake)
        status[a[goal]] = 1
        status[a[~goal & stop]] = 2
        status[a[~goal & ~stop & cannot]] = 3
        alive[a] = ~over & ~goal & ~stop & ~cannot
    for arr in cap_at.values():  # paths that ended early keep their final capital
        arr[np.isnan(arr)] = capital[np.isnan(arr)]
    q = lambda x: {k: float(np.quantile(x, v)) for k, v in (("p05", .05), ("p25", .25), ("median", .5), ("p75", .75), ("p95", .95))}
    by_h = {}
    for h in report_h:
        if h > horizon_h:
            continue
        m = h * 60
        by_h[str(h)] = {"p20": float((hit[20] <= m).mean()), "p50": float((hit[50] <= m).mean()),
                        "p100": float((hit[100] <= m).mean()), "lost_most": float((lost_most <= m).mean()),
                        "milestones": {str(lv): float((hit[lv] <= m).mean()) for lv in LEVELS},
                        "capital": q(cap_at[h])}
    reached = np.isfinite(hit[100])
    # still "running" but no stake in the last quarter of the horizon: held below the 1 USDT minimum, in effect stuck
    frozen = (status == 0) & (horizon - last_trade > horizon / 4)
    return {"policy": policy, "risk": risk, "accuracy": "empirical" if beta else accuracy,
            "signals_per_hour": signals_per_hour, "payout": payout, "paths": paths, "horizon_h": horizon_h,
            "min_stake": min_stake, "by_horizon": by_h,
            "end": {"goal": float((status == 1).mean()), "risk_stop": float((status == 2).mean()),
                    "cannot_stake": float((status == 3).mean()), "frozen_below_minimum": float(frozen.mean()),
                    "running": float(((status == 0) & ~frozen).mean())},
            "never_staked": float((contracts == 0).mean()),
            "max_drawdown": q(max_dd), "final_capital": q(capital),
            "histogram": np.histogram(capital, bins=[0, 2, 5, 8, 10, 12, 15, 20, 30, 50, 100, 1e9])[0].tolist(),
            "contracts": q(contracts.astype(float)),
            "contracts_to_goal": q(contracts[reached].astype(float)) if reached.any() else None,
            "mean_stake": float(staked_total.sum() / max(contracts.sum(), 1))}


__all__ = ["simulate", "stakes", "POLICIES"]
