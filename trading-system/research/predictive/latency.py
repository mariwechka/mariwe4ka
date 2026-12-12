"""Effect of entry delay (1, 2, 4, 7, 10 s) on a 6-minute contract, measured on recorded OKX seconds.

For every second t with a last trade price: the 6-minute direction from t, and from t + d to t + 6 min (expiry is
fixed by the decision, so a late entry shortens the contract). agreement(d) = 2 * P(same direction) - 1 shrinks a
model edge: accuracy(d) ~= 0.5 + (accuracy(0) - 0.5) * agreement(d), if the edge is carried by the whole move.
Run: python -m research.predictive.latency MICRO.sqlite3 [OUT.json]"""
import json
import sqlite3
import sys

import numpy as np
import pandas as pd

DELAYS = (0, 1, 2, 4, 7, 10)
HORIZON_S = 360
BREAK_EVEN = 1 / 1.85


def study(path, accuracy=.564):
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    frame = pd.read_sql("SELECT symbol, sec, last_px, spread_bp FROM seconds WHERE last_px IS NOT NULL", db)
    out = {"accuracy_at_0": accuracy, "symbols": {}}
    for sym, f in frame.groupby("symbol"):
        px = f.set_index("sec").last_px
        px = px.reindex(range(int(px.index.min()), int(px.index.max()) + 1)).ffill()  # last trade price each second
        if len(px) < HORIZON_S + 60:
            continue
        end = px.shift(-HORIZON_S)
        base = np.sign(end - px)
        rows = {}
        for d in DELAYS:
            late = np.sign(end - px.shift(-d))
            ok = base.notna() & late.notna() & (base != 0) & (late != 0)
            agree = float((base[ok] == late[ok]).mean()) if ok.any() else None
            factor = 2 * agree - 1 if agree is not None else None
            slip = ((px.shift(-d) / px - 1).abs() * 1e4)[ok]
            acc = .5 + (accuracy - .5) * factor if factor is not None else None
            rows[str(d)] = {"n": int(ok.sum()), "same_direction": agree, "edge_kept": factor,
                            "implied_accuracy": acc, "above_break_even": acc is not None and acc > BREAK_EVEN,
                            "median_move_bp": float(slip.median()) if len(slip) else None,
                            "p90_move_bp": float(slip.quantile(.9)) if len(slip) else None}
        out["symbols"][sym] = {"hours": round(len(px) / 3600, 2), "median_spread_bp": float(f.spread_bp.median()),
                               "delays": rows}
    return out


if __name__ == "__main__":
    res = study(sys.argv[1])
    if len(sys.argv) > 2:
        with open(sys.argv[2], "w", encoding="utf-8") as fh:
            json.dump(res, fh, indent=1)
    print(json.dumps(res, indent=1))
