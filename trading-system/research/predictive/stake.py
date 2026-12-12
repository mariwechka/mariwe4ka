"""Dynamic Stake Intelligence Engine: how much of the virtual capital a contract may risk, or HOLD.

Pure functions; the same code sizes shadow ledgers and Monte Carlo paths. Rules are registered in protocol39.
"""
import math

from research.predictive.protocol39 import PROTOCOL

MIN_STAKE = 1.0
RISK = PROTOCOL["risk_levels"]
POLICIES = ("fixed_1", "proportional_05", "proportional_10", "proportional_20", "signal_scaled", "ev_scaled",
            "kelly_025", "kelly_05", "kelly_1", "kelly_conservative", "risk_constrained_kelly", "drawdown_limited",
            "profit_protect")


def kelly(p, payout):
    """Kelly fraction for a binary bet that wins `payout` per unit or loses the unit."""
    return max(0., (payout * p - (1 - p)) / payout)


def lower_bound(p, n_eff, z=1.645):
    return max(0., p - z * math.sqrt(p * (1 - p) / max(n_eff, 1)))


def raw_fraction(policy, p, p_low, payout, capital, peak, dd_stop):
    p_be = 1 / (1 + payout)
    ev = payout * p - (1 - p)
    k = kelly(p, payout)
    drawdown = 1 - capital / peak if peak > 0 else 0.
    return {
        "fixed_1": MIN_STAKE / capital if capital > 0 else 0.,
        "proportional_05": .05, "proportional_10": .10, "proportional_20": .20,
        "signal_scaled": .20 * min(max((p - p_be) / .05, 0.), 1.),
        "ev_scaled": min(max(2 * ev, 0.), .20),
        "kelly_025": .25 * k, "kelly_05": .5 * k, "kelly_1": k,
        "kelly_conservative": .5 * kelly(p_low, payout),
        "risk_constrained_kelly": k,
        "drawdown_limited": .5 * k * max(0., 1 - drawdown / dd_stop),
        "profit_protect": .5 * k * max(0., capital - max(10., 10 + .5 * (peak - 10))) / capital if capital > 0 else 0.,
    }[policy]


def propose(policy, capital, peak, p, n_eff, payout=.85, p_flat=0., risk="R1", admitted=False, start=10.):
    """Proposed stake with the reasons. `admitted` False means the execution stake is 0 whatever the proposal."""
    limits = RISK[risk]
    reasons = []
    out = {"policy": policy, "risk": risk, "capital": capital, "stake": 0., "proposed": 0., "fraction": 0.,
           "max_stake": limits["max_stake"] * capital, "reasons": reasons}
    if p is None or n_eff is None:
        reasons.append("win probability unknown: stake 0")
        return out
    p_low = lower_bound(p, n_eff)
    ev = (1 - p_flat) * (payout * p - (1 - p))
    out.update(p=p, p_low=p_low, ev_per_unit=ev, break_even=1 / (1 + payout))
    peak = max(peak, capital)
    drawdown = 1 - capital / peak
    if drawdown >= limits["dd_stop"]:
        reasons.append(f"drawdown {drawdown:.1%} reached the {limits['dd_stop']:.0%} stop of risk level {risk}")
        return out
    if ev <= 0:
        reasons.append(f"expected value {ev:+.4f} per unit is not positive")
        return out
    fraction = min(raw_fraction(policy, p, p_low, payout, capital, peak, limits["dd_stop"]), limits["max_stake"])
    if policy == "risk_constrained_kelly":
        floor = peak * (1 - limits["dd_stop"])
        fraction = min(fraction, max(0., capital - floor) / capital)
    stake = math.floor(fraction * capital * 100) / 100
    if policy == "fixed_1" and stake < MIN_STAKE <= limits["max_stake"] * capital:
        stake = MIN_STAKE
    out.update(proposed=stake, fraction=stake / capital if capital else 0., win=stake * payout, loss=stake,
               expected=stake * ev)
    if stake < MIN_STAKE:
        reasons.append(f"economically justified stake {stake:.2f} is below the 1 USDT minimum (HOLD, not rounded up)")
        return out
    if capital - stake < 0 or stake >= capital:
        reasons.append("stake would risk the whole capital")
        return out
    if not admitted:
        reasons.append("model not admitted: shadow stake only, execution stake 0")
        return out
    out["stake"] = stake
    return out
