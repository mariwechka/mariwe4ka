"""Frozen prospective ablations. All results reference the Paper label ledger."""
from collections import defaultdict, deque
from contextlib import closing
import json
import math
import statistics

from research.fixed_lab_signals import HORIZONS_MIN

VERSION = "fixed-shadow-v1"
FEATURES_MS = 5000
PAYOUT = .85
MATURITY_MS = 15 * 60_000 + 3500
BLOCK_MS = 30 * 60_000


class BookWindow:
    """One observed exchange snapshot per second, with no synthetic samples."""

    def __init__(self):
        self.points = deque(maxlen=18)

    def record(self, ts, bids, asks):
        totals = [(sum(float(r[1]) for r in bids[:n]), sum(float(r[1]) for r in asks[:n]))
                  for n in (1, 3, 5)]
        imbalance = [(buy - sell) / (buy + sell) if buy + sell else 0.0 for buy, sell in totals]
        bid, ask = float(bids[0][0]), float(asks[0][0])
        mid = (bid + ask) / 2
        point = (ts, imbalance, (ask - bid) / mid, mid, sum(totals[-1]))
        if self.points and self.points[-1][0] // 1000 == ts // 1000:
            self.points[-1] = point
        else:
            self.points.append(point)

    def at(self, ts):
        rows = [point for point in self.points if 0 <= ts - point[0] <= FEATURES_MS]
        if len(rows) < 3 or rows[-1][0] - rows[0][0] < 2000:
            return None
        now, levels, spread, mid, depth = rows[-1]
        prior = rows[0]
        mean = statistics.mean(row[1][2] for row in rows)
        return {"at_ms": now, "imbalance_1": levels[0], "imbalance_3": levels[1], "imbalance_5": levels[2],
                "mean_imbalance_5": mean, "samples": len(rows), "span_ms": now - prior[0],
                "spread_change": spread - prior[2], "mid_change": mid / prior[3] - 1,
                "depth_change": depth / prior[4] - 1 if prior[4] else None}


def _bounded(value):
    return max(-1.0, min(1.0, value))


def hypotheses(snapshot, book):
    """Registered rules. Unknown probabilities stay null while the hypotheses run in shadow."""
    tech, micro, moves = snapshot["technical"], snapshot["micro"], snapshot["roc"]
    if not book or not tech or any(moves.get(str(h)) is None for h in (5, 60, 900)):
        return None
    if micro["spread"] > .00065 or micro["depth_quote"] < 1500 or micro["trades_15s"] < 5:
        return None
    atr = max(tech["atr_pct"] or 0, .00012)
    noise = max(micro["realized_vol"], .00008)
    stages = {"entry_5s": _bounded(moves["5"] / noise), "local_1m": _bounded(moves["60"] / atr),
              "context_15m": _bounded(moves["900"] / (4 * atr)),
              "ema21_50": _bounded(tech["ema_trend"] / (2 * atr))}
    scores = {
        "book": .20 * book["imbalance_1"] + .25 * book["imbalance_3"] + .55 * book["mean_imbalance_5"],
        "flow": micro["flow"],
        "chart": .10 * stages["entry_5s"] + .35 * stages["local_1m"] +
                 .25 * stages["context_15m"] + .30 * stages["ema21_50"],
        "regime": snapshot["signals"]["regime"],
    }
    scores["combined"] = .35 * scores["book"] + .35 * scores["flow"] + .30 * scores["chart"]
    decisions = {name: "UP" if value >= .25 else "DOWN" if value <= -.25 else "HOLD"
                 for name, value in scores.items()}
    regime = snapshot["regime"]
    persistence = 8 if regime.startswith("strong") else 5 if regime.startswith("weak") else 2 if regime in (
        "impulse", "high_volatility") else 3
    ranks = {h: abs(scores["combined"]) / (1 + abs(math.log(h / persistence))) for h in HORIZONS_MIN}
    winner = max(ranks, key=ranks.get) if decisions["combined"] != "HOLD" else None
    return {"version": VERSION, "scores": scores, "directions": decisions, "minutes": winner,
            "ranks": ranks, "persistence": persistence, "regime": regime, "scales": stages,
            "book": book, "flow": micro["flow"], "cvd": micro["cvd_window"], "microprice": micro["microprice"],
            "volume_ratio": tech["volume_ratio"], "support": tech["support"], "resistance": tech["resistance"],
            "probabilities": None}


def audit(root, as_of):
    from research.fixed_time import open_db

    with closing(open_db(root, readonly=True)) as db:
        rows = db.execute("""SELECT s.symbol,s.issued_ms,json_extract(s.data,'$.shadow') AS decision,
                                     json_group_object(f.minutes,f.outcome) AS labels
                              FROM lab_scans s JOIN lab_forecasts f USING(symbol,issued_ms)
                              WHERE s.issued_ms BETWEEN ? AND ? AND json_extract(s.data,'$.shadow.version')=?
                              GROUP BY s.symbol,s.issued_ms
                              HAVING count(f.outcome)=?
                              ORDER BY s.issued_ms,s.symbol""",
                          (as_of - 86_400_000, as_of - MATURITY_MS, VERSION, len(HORIZONS_MIN))).fetchall()
    return evaluate(rows)


def evaluate(rows):
    """Paired empirical EV per opportunity in stake units, with HOLD and refunds at zero."""
    metrics = defaultdict(lambda: dict(wins=0, losses=0, flat=0, void=0, hold=0, net=0.0))
    blocks = defaultdict(lambda: defaultdict(float))
    comparisons = ("book", "flow", "chart", "regime", "fixed_1", "fixed_5", "fixed_15")
    opportunities = 0

    def score(name, direction, outcome):
        row = metrics[name]
        key = ("hold" if direction == "HOLD" else "void" if outcome == "VOID" else "flat" if outcome == "FLAT"
               else "wins" if direction == outcome else "losses")
        value = PAYOUT if key == "wins" else -1.0 if key == "losses" else 0.0
        row[key] += 1
        row["net"] += value
        return value

    for row in rows:
        pick, labels = json.loads(row["decision"]), json.loads(row["labels"])
        if set(labels) != {str(h) for h in HORIZONS_MIN} or not all(labels.values()):
            continue
        opportunities += 1
        directions = pick["directions"]
        combined = directions["combined"]
        # Fixed 3 minutes for all feature ablations. The adaptive comparison
        # uses the same combined direction and the same issue cohort.
        at_three = {name: score(name, direction, labels["3"]) for name, direction in directions.items()}
        for horizon in HORIZONS_MIN:
            score(f"fixed_{horizon}", combined, labels[str(horizon)])
        adaptive = score("adaptive", combined, labels[str(pick["minutes"] or 3)])
        block = row["issued_ms"] // BLOCK_MS
        for name in comparisons:
            if name in at_three:
                difference = at_three["combined"] - at_three[name]
            else:
                label = labels[name.split("_")[1]]
                fixed = PAYOUT if combined == label else -1 if combined != "HOLD" and label in ("UP", "DOWN") else 0
                difference = adaptive - fixed
            blocks[name][block] += difference

    tests = {}
    for name, deltas in blocks.items():
        positive, negative = (sum(value > 1e-9 for value in deltas.values()),
                              sum(value < -1e-9 for value in deltas.values()))
        n = positive + negative
        # Bonferroni over the seven registered paired comparisons. Adjacent
        # blocks can still be dependent. This is evidence for research only.
        p = min(1.0, 2 * len(comparisons) * sum(math.comb(n, k) for k in range(min(positive, negative) + 1)) /
                (2 ** n)) if n >= 20 else None
        tests[name] = {"blocks": len(deltas), "nonzero_blocks": n, "adjusted_sign_p": p}
    return {"version": VERSION, "opportunities": opportunities, "metrics": dict(metrics), "paired": tests}
