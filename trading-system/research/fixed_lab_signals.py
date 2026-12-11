"""Registered technical rules and deterministic whole-minute horizon selection."""
import math

HORIZONS_MIN = (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 15)
VERSION = "fixed-lab-v1"
STRATEGIES = {
    "trend": ("ema", .60, 7), "momentum": ("momentum", .65, 2), "reversion": ("reversion", .80, 4),
    "book": ("book", .38, 1), "flow": ("flow", .62, 2), "reversal": ("reversal", .80, 3),
    "breakout": ("breakout", .80, 5), "volume": ("volume", .75, 3), "cross_market": ("peer", .75, 4),
    "logistic": (None, 0, None), "gradient": (None, 0, None), "ensemble": ("composite", .58, None),
    "adaptive": ("regime", .55, None), "random_control": (None, 0, 3),
}


def signal_factors(technical, micro, moves, price):
    marker = lambda key: technical.get(key) or 0
    clamp = lambda x: max(-1.0, min(1.0, x))
    noise = max(micro["realized_vol"], .00008)
    short = moves.get("5") or 0
    middle = moves.get("30") or 0
    atr = max(marker("atr_pct"), .00012)
    momentum = clamp((short + middle / 2) / (1.1 * noise))
    ema = clamp(marker("ema_trend") / (1.6 * atr)) if technical else 0.0
    reversion = clamp(-marker("mean_distance") / (1.6 * atr)) if technical else 0.0
    reversal = marker("false_breakout") or marker("divergence")
    ratio = marker("volume_ratio")
    facts = {
        "ema": ema, "momentum": momentum, "reversion": reversion, "book": micro["imbalance"],
        "flow": micro["flow"], "reversal": reversal,
        "breakout": marker("breakout") if ratio >= 1.25 else 0.0,
        "volume": clamp(momentum * (ratio - 1)) if ratio > 1.2 else 0.0,
        "peer": clamp(micro["peer_return"] / noise),
    }
    regime = regime_for(technical, micro, facts)
    facts["composite"] = .30 * momentum + .25 * facts["book"] + .25 * facts["flow"] + .20 * ema
    if regime in ("strong_up", "strong_down", "weak_up", "weak_down"):
        facts["regime"] = .45 * ema + .30 * momentum + .25 * facts["flow"]
    elif regime in ("range", "consolidation", "low_volatility", "potential_reversal"):
        facts["regime"] = .65 * (reversal or reversion) + .35 * facts["book"]
    else:
        facts["regime"] = .45 * momentum + .30 * facts["flow"] + .25 * facts["book"]
    return regime, facts


def regime_for(technical, micro, facts):
    if facts["reversal"]:
        return "potential_reversal"
    volatility = micro["realized_vol"]
    if volatility > .002:
        return "high_volatility"
    if abs(facts["momentum"]) > .75 and abs(facts["flow"]) > .55:
        return "impulse"
    adx = technical.get("adx") or 0
    trend = facts["ema"]
    if adx >= 24 and abs(trend) >= .5:
        return "strong_up" if trend > 0 else "strong_down"
    if adx >= 17 and abs(trend) >= .35:
        return "weak_up" if trend > 0 else "weak_down"
    if volatility < .00008:
        return "low_volatility"
    if 0 < (technical.get("boll_width") or 0) < .001:
        return "consolidation"
    return "range" if technical else "uncertain"


def expected_value(probabilities, direction, payout):
    opposite = "DOWN" if direction == "UP" else "UP"
    return probabilities[direction] * payout / 100 - probabilities[opposite]


def select_candidate(strategy, snapshots, models, payout, fixed_override=None):
    key, threshold, fixed = STRATEGIES[strategy]
    acceptable = []
    rejected = {}
    for symbol, snap in snapshots.items():
        micro = snap["micro"]
        if micro["spread"] > .00065 or micro["depth_quote"] < 1500 or micro["trades_15s"] < 5:
            rejected[symbol] = "spread, depth or tape activity below protocol"
            continue
        regime, facts = snap["regime"], snap["signals"]
        if strategy == "random_control":
            # A reproducible, isolated control. Its result cannot influence other accounts.
            import hashlib
            seed = f"{symbol}:{snap['issued_ms'] // 10000}:{VERSION}"
            score = 1.0 if hashlib.sha256(seed.encode()).digest()[0] & 1 else -1.0
        else:
            score = facts.get(key, 0)
        if key and abs(score) < threshold:
            rejected[symbol] = f"{key} below registered threshold {threshold}"
            continue
        duration = fixed_override or fixed
        for minutes in ((duration,) if duration else HORIZONS_MIN):
            model = models.get((symbol, minutes, strategy if key is None else "reference"))
            p = model["probabilities"](snap) if model else None
            if strategy in ("logistic", "gradient") and not p:
                rejected[symbol] = "calibrated model not available"
                continue
            if key is None and strategy != "random_control":
                score = p["UP"] - p["DOWN"]
                if abs(score) < .05:
                    rejected[symbol] = "model directions too close"
                    continue
            direction = "UP" if score > 0 else "DOWN"
            ev = expected_value(p, direction, payout) if p else None
            if strategy in ("logistic", "gradient", "adaptive", "ensemble") and ev is not None and ev <= 0:
                rejected[symbol] = "modeled value after payout is non-positive"
                continue
            durable = 8 if regime.startswith("strong") else 5 if regime.startswith("weak") else 2 if regime in ("impulse", "high_volatility") else 3
            if ev is None:
                # Horizon suitability is a pre-registered ordinal score, never a probability or EV.
                persistence = 1 / (1 + abs(math.log(minutes / durable)))
                strength = abs(score) * persistence
                basis = (f"registered {minutes} min; {regime}; uncalibrated" if duration is not None else
                         f"scenario persistence {durable} min in {regime}; uncalibrated")
                uncertainty = None
            else:
                entropy = -sum(v * math.log(v) for v in p.values() if v > 0) / math.log(3)
                uncertainty = entropy
                strength = ev / math.sqrt(minutes) - .06 * entropy
                basis = "modeled net value per square-root minute, entropy penalty"
            rank = strength - min(.25, micro["spread"] * 100) + min(.04, math.log1p(micro["depth_quote"] / 1500) / 150)
            supports = {k: v for k, v in facts.items() if abs(v) >= .25 and v * score > 0}
            opposes = {k: v for k, v in facts.items() if abs(v) >= .25 and v * score < 0}
            acceptable.append({"symbol": symbol, "minutes": minutes, "direction": direction, "rank": rank, "signal": score,
                               "basis": basis, "regime": regime, "expected_value": ev, "probabilities": p,
                               "uncertainty": uncertainty, "model": model["version"] if model else VERSION,
                               "supporting": supports, "opposing": opposes, "features": snap})
    acceptable.sort(key=lambda c: (-c["rank"], c["symbol"], c["minutes"]))
    if not acceptable:
        return None, {"rejected": rejected}
    best = acceptable[0]
    alternatives = [{key: x[key] for key in ("symbol", "minutes", "direction", "rank")} for x in acceptable[1:6]]
    return best, {"rejected": rejected, "lower_rank": alternatives}
