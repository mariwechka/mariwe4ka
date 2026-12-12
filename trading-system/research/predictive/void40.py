"""Stage 40 VOID audit and the execution-quality predictor (protocol40 EXECUTION). Read-only on copies.

Run: python -m research.predictive.void40 FIXED_TIME.sqlite3 MICRO.sqlite3 PREDICTIVE.sqlite3 OUT.json
"""
import json
import math
import sqlite3
import sys
from datetime import datetime, timezone

import numpy as np

ENTRY_S, SETTLE_S = 1.7, 2.0  # laboratory windows: entry [100, 1800] ms, settlement [expiry, expiry + 2 s]
# Logistic recalibration fitted by this module on 12.12.2026 (earlier half of 4 525 laboratory bets, tested on the
# later half: Brier 0.232 against 0.269 for a constant rate). Frozen; a refit is a new protocol version.
EXEC_RECAL = (-0.3347, 0.2425)
SYSTEM = ("process_gap", "process_restart", "process_stopped", "feed_interrupted", "account_limit")


def execution_probability(rate, a=0., b=1.):
    """P(entry tick) x P(settlement tick) for a Poisson trade stream; (a, b) is the logistic recalibration."""
    if rate is None or not math.isfinite(rate):
        return None
    raw = (1 - math.exp(-rate * ENTRY_S)) * (1 - math.exp(-rate * SETTLE_S))
    raw = min(max(raw, 1e-4), 1 - 1e-4)
    return 1 / (1 + math.exp(-(a + b * math.log(raw / (1 - raw)))))


def recent_rate(micro, symbol, now_s, window=60):
    """Trades per second over the previous window from the order-book recorder; None without coverage."""
    row = micro.execute("SELECT count(*),sum(trades) FROM seconds WHERE symbol=? AND sec>=? AND sec<?",
                        (symbol, now_s - window, now_s)).fetchone()
    return None if not row or row[0] < window * .8 else (row[1] or 0) / window


def _ro(path):
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db


def lab_rows(path):
    with _ro(path) as db:
        rows = db.execute("""SELECT b.symbol,b.decision_ms,b.state,b.outcome,b.void_reason,b.entry_lag,
                json_extract(s.data,'$.micro.trades_15s') AS trades_15s
            FROM lab_bets b LEFT JOIN lab_scans s ON s.symbol=b.symbol AND s.issued_ms=b.decision_ms
            WHERE b.state IN ('closed','skipped')""").fetchall()
    out = []
    for r in rows:
        system = r["outcome"] in SYSTEM or (r["void_reason"] or "") in SYSTEM
        failed = r["outcome"] in ("entry_timeout", "entry_price_moved") or r["outcome"] == "VOID"
        t = datetime.fromtimestamp(r["decision_ms"] / 1000, timezone.utc)
        out.append({"symbol": r["symbol"], "ms": r["decision_ms"], "hour": t.hour, "weekend": t.weekday() >= 5,
                    "system": system, "failed": failed and not system, "reason": r["void_reason"] or r["outcome"],
                    "rate": None if r["trades_15s"] is None else r["trades_15s"] / 15})
    return out


def group(rows, key):
    acc = {}
    for r in rows:
        g = acc.setdefault(str(key(r)), {"bets": 0, "failed": 0, "system": 0})
        g["bets"] += 1
        g["failed"] += r["failed"]
        g["system"] += r["system"]
    for g in acc.values():
        g["failed_share"] = g["failed"] / max(g["bets"] - g["system"], 1)
    return acc


def calibrate(rows):
    """Fit (a, b) on the earlier half, test on the later half; compare Brier with a constant rate."""
    data = sorted((r for r in rows if not r["system"] and r["rate"] is not None), key=lambda r: r["ms"])
    half = len(data) // 2
    x = np.array([math.log(p / (1 - p)) for p in (min(max(execution_probability(r["rate"]), 1e-4), 1 - 1e-4) for r in data)])
    y = np.array([0. if r["failed"] else 1. for r in data])
    from sklearn.linear_model import LogisticRegression
    model = LogisticRegression(C=1e6).fit(x[:half, None], y[:half])
    a, b = float(model.intercept_[0]), float(model.coef_[0, 0])
    test_x, test_y = x[half:], y[half:]
    raw = 1 / (1 + np.exp(-test_x))
    fit = 1 / (1 + np.exp(-(a + b * test_x)))
    base = np.full_like(test_y, y[:half].mean())
    bins = []
    for lo, hi in ((0, .5), (.5, .7), (.7, .85), (.85, .95), (.95, 1.01)):
        m = (fit >= lo) & (fit < hi)
        bins.append({"range": [lo, min(hi, 1)], "n": int(m.sum()), "predicted": float(fit[m].mean()) if m.any() else None,
                     "observed": float(test_y[m].mean()) if m.any() else None})
    gates = []
    for thr in (.5, .6, .7, .8, .9):
        keep = fit >= thr
        gates.append({"threshold": thr, "kept_share": float(keep.mean()),
                      "failed_share_kept": float(1 - test_y[keep].mean()) if keep.any() else None,
                      "failed_share_all": float(1 - test_y.mean())})
    return {"fit_rows": int(half), "test_rows": int(len(test_y)), "a": float(a), "b": float(b),
            "brier_raw": float(((raw - test_y) ** 2).mean()), "brier_recalibrated": float(((fit - test_y) ** 2).mean()),
            "brier_constant": float(((base - test_y) ** 2).mean()), "bins": bins, "gates": gates}


def micro_gaps(path):
    with _ro(path) as db:
        rows = db.execute("""SELECT symbol,(sec/3600)%24 AS hour,count(*) AS seconds,
                sum(trades=0) AS empty, min(sec) AS first, max(sec) AS last FROM seconds GROUP BY symbol,hour""").fetchall()
        quality = db.execute("SELECT value FROM meta WHERE key='quality'").fetchone()
    return {"by_symbol_hour": [dict(r) | {"empty_share": r["empty"] / r["seconds"]} for r in rows],
            "quality": json.loads(quality[0]) if quality else None}


def shadow_voids(path):
    with _ro(path) as db:
        return [dict(r) for r in db.execute("""SELECT track,symbol,count(*) AS signals,
            sum(outcome='VOID') AS voids, group_concat(DISTINCT void_reason) AS reasons
            FROM decisions WHERE action IN ('UP','DOWN') AND outcome IS NOT NULL GROUP BY track,symbol""")]


def main(fixed, micro, predictive, out):
    rows = lab_rows(fixed)
    doc = {"lab": {"bets": len(rows), "failed": sum(r["failed"] for r in rows), "system": sum(r["system"] for r in rows),
                   "by_symbol": group(rows, lambda r: r["symbol"]),
                   "by_hour": group(rows, lambda r: r["hour"]),
                   "by_weekend": group(rows, lambda r: "weekend" if r["weekend"] else "weekday"),
                   "by_symbol_weekend": group(rows, lambda r: f"{r['symbol']}|{'weekend' if r['weekend'] else 'weekday'}"),
                   "reasons": group(rows, lambda r: r["reason"])},
           "predictor": calibrate(rows), "micro": micro_gaps(micro), "shadow": shadow_voids(predictive)}
    with open(out, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=1, default=float)
    p = doc["predictor"]
    print(json.dumps({"bets": doc["lab"]["bets"], "failed": doc["lab"]["failed"], "brier": [p["brier_constant"], p["brier_raw"],
                      p["brier_recalibrated"]], "a_b": [p["a"], p["b"]], "gates": p["gates"]}, indent=0))


if __name__ == "__main__":
    main(*sys.argv[1:5])
