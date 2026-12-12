"""Decision Engine: UP, DOWN or HOLD with the reasons. HOLD is the default answer, not an error."""
import math

from research.predictive.protocol import PROTOCOL

PAYOUT = PROTOCOL["decision"]["payout"]
EV_MIN = PROTOCOL["decision"]["ev_threshold"]


def expected_value(p_up, p_flat, payout=PAYOUT):
    p_dir = max(p_up, 1 - p_up)
    return payout * p_dir * (1 - p_flat) - (1 - p_dir) * (1 - p_flat)


def entropy(p_up, p_flat):
    probs = [p_up * (1 - p_flat), (1 - p_up) * (1 - p_flat), p_flat]
    return -sum(p * math.log(p) for p in probs if p > 0) / math.log(3)


def conservative_ev(p_up, p_flat, n_eff, payout=PAYOUT):
    """EV at the lower edge of a one-sided 95% interval of the directional probability (normal approximation)."""
    p_dir = max(p_up, 1 - p_up)
    lower = p_dir - 1.645 * math.sqrt(p_dir * (1 - p_dir) / max(n_eff, 1))
    return payout * lower * (1 - p_flat) - (1 - lower) * (1 - p_flat)


def decide(predictions, row_by_symbol, model_status, busy, n_eff=1000, payout=PAYOUT):
    """predictions: {symbol: {h: {"p_up", "p_flat"} | None}}. Returns the decision and every candidate."""
    reasons, candidates = [], []
    for symbol, per_h in predictions.items():
        for h, p in per_h.items():
            if p is None:
                continue
            ev = expected_value(p["p_up"], p["p_flat"], payout)
            candidates.append({"symbol": symbol, "horizon": h, "p_up": p["p_up"], "p_down": 1 - p["p_up"],
                               "p_flat": p["p_flat"], "ev": ev, "ev_conservative": conservative_ev(p["p_up"], p["p_flat"], n_eff, payout),
                               "uncertainty": entropy(p["p_up"], p["p_flat"]),
                               "direction": "UP" if p["p_up"] >= .5 else "DOWN",
                               "regime": (row_by_symbol.get(symbol) or {}).get("regime")})
    if not candidates:
        reasons.append("no complete feature row: market data is missing or still warming up")
    best = max(candidates, key=lambda c: c["ev"], default=None)
    if best and best["ev"] <= EV_MIN:
        reasons.append(f"best expected value {best['ev']:+.4f} per stake is not above the threshold {EV_MIN:+.2f}")
    if model_status != "champion":
        reasons.append(f"model status is '{model_status}': it has not passed the holdout, so no paper money is used")
    if busy:
        reasons.append("one contract is already open")
    action = best["direction"] if best and best["ev"] > EV_MIN and not busy else "HOLD"
    if best and action != "HOLD":
        row = row_by_symbol.get(best["symbol"]) or {}
        best["explanation"] = explain(best, row)
    return {"action": action, "paper_allowed": action != "HOLD" and model_status == "champion",
            "best": best, "reasons": reasons, "candidates": sorted(candidates, key=lambda c: -c["ev"])[:10]}


def explain(c, row):
    """Plain-language evidence for and against the chosen direction, from the feature row."""
    sign = 1 if c["direction"] == "UP" else -1
    checks = [("5-minute momentum", row.get("roc5")), ("15-minute momentum", row.get("roc15")),
              ("EMA 9/21 trend", row.get("ema_gap_9_21")), ("aggressive flow (5 min)", row.get("delta5")),
              ("BTC move (5 min)", row.get("peer_roc5")), ("VWAP position", row.get("vwap60_gap"))]
    supporting = [name for name, v in checks if v is not None and v == v and sign * v > 0]
    opposing = [name for name, v in checks if v is not None and v == v and sign * v < 0]
    return {"supporting": supporting, "opposing": opposing, "regime": row.get("regime")}
