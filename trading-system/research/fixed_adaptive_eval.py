"""Mature paired cohorts and UTC calibration for the registered shadow selector."""
from collections import Counter, defaultdict
from contextlib import closing
import json
import math

from research.fixed_adaptive import MINUTE, VERSION
from research.fixed_lab_signals import HORIZONS_MIN

DAY = 86_400_000
CLASS = ("UP", "DOWN", "FLAT")
BLOCK = 30 * MINUTE
MATURE = 15 * MINUTE + 3500


def read_cohort(root, lo, hi):
    from research.fixed_time import open_db

    with closing(open_db(root, readonly=True)) as db:
        rows = db.execute("""SELECT s.issued_ms,s.symbol,json_extract(s.data,'$.adaptive_research') signal,
                              json_group_object(f.minutes,f.outcome) labels
                            FROM lab_scans s JOIN lab_forecasts f USING (symbol,issued_ms)
                            WHERE s.issued_ms>=? AND s.issued_ms<? AND
                              json_extract(s.data,'$.adaptive_research.version')=?
                            GROUP BY s.issued_ms,s.symbol HAVING count(f.outcome)=?
                            ORDER BY s.issued_ms,s.symbol""", (lo, hi, VERSION, len(HORIZONS_MIN))).fetchall()
    for row in rows:
        yield row["issued_ms"], row["symbol"], json.loads(row["signal"]), json.loads(row["labels"])


def _classes(counts, prior=None, weight=0):
    return {label: (counts[label] + 1 + (prior[label] * weight if prior else 0)) /
            (sum(counts.values()) + len(CLASS) + weight) for label in CLASS}


def calibrate(root, cut):
    """One opportunity per 30m bucket and exact key, across the three assets."""
    buckets = defaultdict(lambda: [dict(), dict(), dict()])
    boundaries = (cut - 6 * DAY, cut - 3 * DAY, cut)
    baseline = defaultdict(Counter)
    seen = set()
    for stamp, _, pick, labels in read_cohort(root, cut - 15 * DAY, cut - MATURE):
        if "C" not in pick.get("chosen", ()):
            continue
        row = pick["policies"]["C"]
        block = stamp // BLOCK
        phase = sum(stamp >= end for end in boundaries[:2])
        if stamp + 2 * MATURE >= boundaries[phase]:
            continue
        for h in HORIZONS_MIN:
            label = labels[str(h)]
            if label in CLASS:
                buckets[pick["regime"], row["method"], row["direction"], h][phase].setdefault(block, label)
                if phase == 0 and (h, block) not in seen:
                    seen.add((h, block))
                    baseline[h][label] += 1
    model, audit = {}, {}
    for key, (train, calibration, test) in buckets.items():
        sizes = [len(train), len(calibration), len(test)]
        details = {"counts": sizes}
        audit["|".join(map(str, key))] = details
        if any(got < minimum for got, minimum in zip(sizes, (120, 40, 40))):
            continue
        p = _classes(Counter(calibration.values()), _classes(Counter(train.values())), 20)

        def brier(prob):
            return sum(sum((prob[k] - (k == observed)) ** 2 for k in CLASS) for observed in test.values()) / len(test)

        score, reference = brier(p), brier(_classes(baseline[key[-1]]))
        # The radius is a conservative stress for independent bounded outcomes,
        # not a venue-profit guarantee. Block dependence is examined separately.
        margin = 1.85 * math.sqrt(math.log(2 * len(HORIZONS_MIN) / .05) / (2 * len(calibration)))
        details.update(brier=score, baseline_brier=reference, margin_ev=margin)
        if score < reference:
            model[key] = {"probabilities": p, "margin_ev": margin}
    return model, audit


def _row():
    return dict(wins=0, losses=0, flat=0, void=0, hold=0, busy=0, stopped=0, unavailable=0,
                net=0., peak=10., drawdown=0., loss_run=0, max_loss_run=0, next_free=0)


def _result(direction, outcome):
    return 0. if direction == "HOLD" or outcome in ("VOID", "FLAT") else .85 if direction == outcome else -1.


def _test(deltas, penalty):
    pos = sum(delta > 1e-9 for delta in deltas.values())
    neg = sum(delta < -1e-9 for delta in deltas.values())
    n = pos + neg
    p = min(1., 2 * penalty * sum(math.comb(n, k) for k in range(min(pos, neg) + 1)) / (2 ** n)) if n >= 20 else None
    return {"blocks": len(deltas), "informative": n, "adjusted_p": p}


def evaluate(rows):
    stats, pairs = defaultdict(_row), defaultdict(lambda: defaultdict(float))
    methods_by_regime = defaultdict(Counter)
    candidates = defaultdict(dict)
    for stamp, symbol, pick, labels in rows:
        candidates[stamp][symbol] = (pick, labels)

    def score(tag, side, h, labels, stamp, cap=False):
        row = stats[tag]
        if side == "UNAVAILABLE":
            row["unavailable"] += 1
            return
        if side == "HOLD" or h is None:
            row["hold"] += 1
            return
        if cap and stamp < row["next_free"]:
            row["busy"] += 1
            return
        if cap and (10 + row["net"] * .10 <= 8 or row["drawdown"] >= .20 or 10 + row["net"] * .10 >= 100):
            row["stopped"] += 1
            return
        label = labels[str(h)]
        if cap:
            row["next_free"] = stamp + h * MINUTE + 3500
        result = _result(side, label)
        key = "wins" if result > 0 else "losses" if result < 0 else label.lower()
        row[key] += 1
        row["net"] += result
        row["loss_run"] = row["loss_run"] + 1 if result < 0 else 0 if result > 0 else row["loss_run"]
        row["max_loss_run"] = max(row["max_loss_run"], row["loss_run"])
        equity = 10 + row["net"] * .10
        row["peak"] = max(row["peak"], equity)
        row["drawdown"] = max(row["drawdown"], 1 - equity / row["peak"])

    common = 0
    for stamp, assets in sorted(candidates.items()):
        for policy in ("A", "B", "C"):
            match = next(((pick, labels) for pick, labels in assets.values() if policy in pick.get("chosen", ())), None)
            if not match:
                score(policy, "HOLD", None, {}, stamp, True)
                continue
            pick, labels = match
            row = pick["policies"][policy]
            score(policy, row["direction"], row["minutes"], labels, stamp, True)
            if policy == "C":
                methods_by_regime[pick["regime"]][row["method"]] += 1
                for name, h in row["alternatives"].items():
                    supported = all(record["ev"] is not None for record in row["horizons"].values())
                    side = row["direction"] if name in ("ordinal", "prior") or supported else "UNAVAILABLE"
                    score(name, side, h, labels, stamp, True)
                for h in HORIZONS_MIN:
                    score(f"fixed_{h}", row["direction"], h, labels, stamp, True)
        anchor = next(((pick, labels) for pick, labels in assets.values() if pick.get("anchor")), None)
        if not anchor:
            continue
        common += 1
        pick, labels = anchor
        for name, side in {**pick["controls"], **{f"without_{k}": v for k, v in pick["ablated"].items()}}.items():
            score(f"3m_{name}", side, 3, labels, stamp)
            if name != "chart" and side != "UNAVAILABLE":
                diff = _result(pick["controls"]["chart"], labels["3"]) - _result(side, labels["3"])
                pairs[name][stamp // BLOCK] += diff

    sensitivity = {}
    for name, deltas in pairs.items():
        # Combine adjacent buckets, including different phases of hour boundaries.
        shifts = []
        for shift in (0, 1):
            merged = defaultdict(float)
            for bucket, value in deltas.items():
                merged[(bucket + shift) // 2] += value
            shifts.append(_test(merged, len(pairs) * 3))
        sensitivity[name] = {"30m": _test(deltas, len(pairs) * 3), "60m": shifts}
    for row in stats.values():
        resolved = row["wins"] + row["losses"]
        total = resolved + sum(row[k] for k in ("flat", "void", "hold", "busy", "stopped", "unavailable"))
        row["per_opportunity"] = row["net"] / total if total else None
        row["per_decisive"] = row["net"] / resolved if resolved else None
        for internal in ("next_free", "peak", "loss_run"):
            row.pop(internal)
    return {"version": VERSION, "common": common, "opportunities": len(candidates), "metrics": dict(stats),
            "methods_by_regime": {name: dict(counts) for name, counts in methods_by_regime.items()}, "paired": sensitivity}
