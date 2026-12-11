"""Stage 36 registered Paper shadow policies; never a wallet or order caller."""
import math

import pandas as pd

from indicators.ta import _wilder
from research.fixed_lab_signals import HORIZONS_MIN, expected_value

VERSION = "fixed-adaptive-v2"
MINUTE = 60_000
PAYOUT = 85
THRESHOLD = .25
WEIGHTS = {"trend": .55, "oscillators": .20, "structure": .15, "participation": .10}
REGIME_PRIORITY = {
    "strong_up": ("breakout", "trend", "chart", "flow", "book"),
    "strong_down": ("breakout", "trend", "chart", "flow", "book"),
    "weak_up": ("chart", "trend", "flow", "book"),
    "weak_down": ("chart", "trend", "flow", "book"),
    "impulse": ("flow", "combined", "book"),
    "potential_reversal": ("reversal", "reversion", "book"),
    "range": ("reversion", "book", "chart"),
    "consolidation": ("breakout", "book", "flow"),
    "high_volatility": ("flow", "book"),
    "low_volatility": ("book", "reversion"),
    "uncertain": (),
}


def neutral_rsi(close, period=14):
    delta = close.diff()
    gain = _wilder(delta.clip(lower=0), period)
    loss = _wilder(-delta.clip(upper=0), period)
    total = gain + loss
    return (100 * gain / total).mask(total == 0, 50)


def clamp(value):
    return max(-1., min(1., value))


def direction(score):
    if score is None or abs(score) < THRESHOLD:
        return "HOLD"
    return "UP" if score > 0 else "DOWN"


def closed_context(chart, timestamp):
    """Only complete time buckets and their exact predecessor qualify."""
    last = timestamp // MINUTE * MINUTE
    cached = chart.context.get(VERSION)
    cache_key = (last, id(chart.context.get("features")))
    if cached and cached[0] == cache_key:
        return cached[1]
    rows = []
    for start in range(last - MINUTE, last - 321 * MINUTE, -MINUTE):
        if start not in chart.minutes:
            break
        rows.append(chart.minutes[start])
    if len(rows) < 60:
        return None
    closes = pd.Series([row[4] for row in reversed(rows)])
    result = {"closed_minutes": len(rows), "rsi": float(neutral_rsi(closes).iloc[-1]),
              "vwap_full_session": rows[-1][0] <= last // 86_400_000 * 86_400_000}
    for minutes in (1, 5, 15, 30, 60):
        span = minutes * MINUTE
        end = timestamp // span * span
        now = chart.minutes.get(end - MINUTE)
        prior = chart.minutes.get(end - span - MINUTE)
        result[f"bar_{minutes}m"] = now[4] / prior[4] - 1 if now and prior and prior[0] >= rows[-1][0] else None
    chart.context[VERSION] = (cache_key, result)
    return result


def factors(snapshot, context, book, tape):
    tech, micro, roc = snapshot["technical"], snapshot["micro"], snapshot["roc"]
    required = ("bar_1m", "bar_5m", "bar_15m")
    if not context or any(context[key] is None for key in required) or roc.get("5") is None:
        return None
    if any(tech.get(key) is None for key in ("atr_pct", "ema_trend", "macd", "volume_ratio", "mean_distance")):
        return None
    atr = max(tech["atr_pct"], .00012)
    noise = max(micro["realized_vol"], .00008)
    price = snapshot["price"]
    impulse = clamp(roc["5"] / noise)
    trend = (.35 * clamp(tech["ema_trend"] / (2 * atr)) + .15 * clamp(context["bar_1m"] / atr)
             + .25 * clamp(context["bar_5m"] / (2 * atr)) + .25 * clamp(context["bar_15m"] / (4 * atr)))
    osc = .5 * clamp((context["rsi"] - 50) / 25) + .5 * clamp(tech["macd"] / price / atr)
    swings = (int(tech["higher_high"]) + int(tech["higher_low"]) -
              int(tech["lower_high"]) - int(tech["lower_low"])) / 2
    pattern = tech["false_breakout"] or tech["divergence"] or tech["breakout"]
    structure = .5 * swings + .5 * pattern
    volume = clamp((tech["volume_ratio"] - 1) * impulse)
    groups = dict(trend=trend, oscillators=osc, structure=structure, participation=volume)
    chart = sum(groups[key] * WEIGHTS[key] for key in WEIGHTS)
    ts = snapshot["observed_tick_ms"]
    flow = micro["flow"] if len(tape) and ts - tape[0][0] >= 14_000 and micro["trades_15s"] >= 5 else None
    book_value = (.2 * book["imbalance_1"] + .25 * book["imbalance_3"] +
                  .55 * book["mean_imbalance_5"]) if book else None
    combined = .70 * chart + .30 * flow if flow is not None else None
    reversion = clamp(-tech["mean_distance"] / (1.6 * atr))
    breakout = tech["breakout"] if tech["volume_ratio"] >= 1.25 else 0
    scores = {"chart": chart, "book": book_value, "flow": flow, "trend": trend,
              "reversion": reversion, "breakout": breakout, "reversal": tech["false_breakout"] or tech["divergence"],
              "cross_market": snapshot["signals"]["peer"] if micro.get("peer_observations", 0) else None,
              "combined": combined}
    ablated = {name: (chart - groups[name] * weight) / (1 - weight) for name, weight in WEIGHTS.items()}
    evidence = {**context, "atr_relative": atr, "momentum_5s": impulse, "groups": groups, "swings": swings,
                "tech": {k: tech.get(k) for k in ("ema_trend", "ema_slope", "sma20", "macd", "adx", "boll_width",
                                                "support", "resistance", "retest", "obv_change", "volume_ratio",
                                                "breakout", "false_breakout", "divergence", "candle_patterns")},
                "vwap": tech["vwap"] if context["vwap_full_session"] else None,
                "cvd": micro["cvd_window"] if tape and ts - tape[0][0] >= 60_000 else None,
                "book": book, "flow": flow, "lag_ms": micro["quote_lag_ms"], "spread": micro["spread"],
                "depth": micro["depth_quote"], "prints_15s": micro["trades_15s"]}
    return scores, ablated, evidence


def horizons(regime, method, score, market, calibration):
    persistence = (8 if regime.startswith("strong") else 5 if regime.startswith("weak") else
                   2 if regime in ("impulse", "high_volatility") else 3)
    original_persistence = persistence
    if method in ("reversal", "reversion", "book") and persistence > 3:
        persistence = 3
    chart = market["technical"]
    key = "resistance" if score > 0 else "support"
    distance = abs(market["price"] / chart[key] - 1) if chart.get(key) else None
    nearby = distance is not None and distance < (chart["atr_pct"] or .00012) / 2
    if nearby and method != "breakout":
        persistence = max(2, persistence - 1)
    ranks = {}
    for minute in HORIZONS_MIN:
        prob = calibration.get((regime, method, direction(score), minute))
        ev = expected_value(prob["probabilities"], direction(score), PAYOUT) if prob else None
        lower = ev - prob["margin_ev"] if prob else None
        entropy = (-sum(p * math.log(p) for p in prob["probabilities"].values() if p > 0) / math.log(3)
                   if prob else None)
        ranks[minute] = {"persistence_rank": abs(score) / (1 + abs(math.log(minute / persistence))),
                         "probabilities": prob["probabilities"] if prob else None,
                         "ev": ev, "conservative": lower,
                         "capital_time": ev / minute if ev is not None else None,
                         "ev_sqrt": ev / math.sqrt(minute) if ev is not None else None,
                         "prior": ev / math.sqrt(minute) - .06 * entropy if ev is not None else None}
    ordinal = max(ranks, key=lambda minute: ranks[minute]["persistence_rank"])
    # Comparing partial model coverage would quietly favor the supported horizons.
    complete = all(row["ev"] is not None for row in ranks.values())
    key = "ev_sqrt" if complete else "persistence_rank"
    best = max(ranks, key=lambda minute: ranks[minute][key])
    alternatives = {"ordinal": ordinal, "prior": original_persistence,
                    **dict.fromkeys(("ev", "conservative", "capital_time", "ev_sqrt"))}
    if complete:
        for metric in ("ev", "conservative", "capital_time", "ev_sqrt"):
            pick = max(ranks, key=lambda minute: ranks[minute][metric])
            if ranks[pick][metric] > 0:
                alternatives[metric] = pick
        eligible = [h for h in HORIZONS_MIN if ranks[h]["ev"] > 0]
        alternatives["prior"] = max(eligible, key=lambda h: ranks[h]["prior"]) if eligible else None
        best = alternatives["ev_sqrt"]
    return best, ranks, alternatives, persistence, distance, key


def decide(market, context, book, tape, calibration):
    policy = {"version": VERSION, "regime": market["regime"], "policies": {}, "controls": {}, "ablated": {}}
    inputs = factors(market, context, book, tape)
    micro = market["micro"]
    if micro["spread"] > .00065 or micro["depth_quote"] < 1500 or micro["trades_15s"] < 5 or not inputs:
        return {**policy, "hold": "insufficient causal history or liquidity"}
    scores, ablated, evidence = inputs
    regime = market["regime"]
    priority = REGIME_PRIORITY.get(regime, ())
    selected = next((name for name in priority if direction(scores[name]) != "HOLD"), None)
    agrees = direction(scores["chart"]) == direction(scores["flow"]) != "HOLD"
    for name, method in (("A", "chart"), ("B", "combined" if agrees else None), ("C", selected)):
        score = scores[method] if method else None
        side = direction(score)
        if side == "HOLD":
            policy["policies"][name] = {"direction": side, "reason": "below threshold or no eligible confirmation",
                                        "method": method, "minutes": None}
            continue
        minutes, ranks, alternatives, persistence, distance, rank_method = horizons(
            regime, method, score, market, calibration if name == "C" else {})
        # Entry timing uses the latest eligible tick; reject a strong move against the chosen side.
        impulse = evidence["momentum_5s"]
        against = impulse * (1 if side == "UP" else -1) < -.85
        policy["policies"][name] = {"direction": side if not against and minutes else "HOLD",
                                    "candidate_direction": side, "score": score, "method": method,
                                    "minutes": minutes if not against else None, "reason": (
                                        "5s impulse strongly opposes direction" if against else
                                        "no positive calibrated horizon" if minutes is None else "fresh tick and liquidity pass"),
                                    "horizons": ranks, "rank_method": rank_method, "alternatives": alternatives,
                                    "persistence_minutes": persistence, "distance_to_level": distance,
                                    "supports": [k for k, v in scores.items() if direction(v) == side],
                                    "opposes": [k for k, v in scores.items() if direction(v) not in (side, "HOLD")]}
    return {**policy, "priority": priority, "evidence": evidence, "scores": scores,
            "controls": {name: direction(value) if value is not None else "UNAVAILABLE" for name, value in scores.items()},
            "ablated": {name: direction(value) for name, value in ablated.items()}}


def choose_asset(observations, name):
    """One contemporaneous asset per policy, using the existing liquidity penalty."""
    options = []
    for symbol, decision in observations.items():
        row = decision["policies"].get(name, {})
        if row.get("minutes") and row.get("direction") != "HOLD":
            rank = row["horizons"][row["minutes"]][row["rank_method"]]
            weight = rank - min(.25, decision["evidence"]["spread"] * 100)
            options.append((weight, symbol))
    return sorted(options, key=lambda option: (-option[0], option[1]))[0][1] if options else None
