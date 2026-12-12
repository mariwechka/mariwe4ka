"""Stage 40 (protocol40 intel-v1): filter hypotheses H1-H9 and accuracy tiers on top of the frozen E2.

Same out-of-fold RF and meta filter as E2 (meta.py); test folds 4-7 of the stage 38 development panel. The RF
out-of-fold predictions are cached in OOF so a stopped run resumes without refitting.
Run: python -m research.predictive.filters40 DATA OUT.json OOF.pkl
"""
import json
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor

import numpy as np
import pandas as pd

from research.predictive import meta as M
from research.predictive import research as R
from research.predictive.features import HORIZONS
from research.predictive.protocol40 import ACCURACY_TIERS, HYPOTHESES, digest

EXPIRIES = (6, 10, 15)
THRESHOLDS = (.55, .575, .60, .625, .65, .675, .70, .75)
NEEDED = ["false_breakout", "rv15", "rv60", "exhaustion", "divergence", "atr_rel", "volume_ratio", "peer_roc5", "delta5"]


def wilson(k, n, z=1.96):
    if not n:
        return None, None
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    m = z * np.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return float(c - m), float(c + m)


def cubes(test):
    ts = np.sort(test.ts.unique())
    t_pos = np.searchsorted(ts, test.ts.to_numpy())
    s_pos = test.symbol.map({s: i for i, s in enumerate(R.SYMBOLS)}).to_numpy()
    h_pos = test.h.map({h: i for i, h in enumerate(HORIZONS)}).to_numpy()
    shape = (len(ts), len(R.SYMBOLS), len(HORIZONS))
    out = {k: np.full(shape, np.nan) for k in ("p", "y", "meta", "pflat")}
    for k in out:
        out[k][t_pos, s_pos, h_pos] = test[k].to_numpy(float)
    flat = np.zeros(shape, bool)
    flat[t_pos, s_pos, h_pos] = test.flat.to_numpy(bool)
    feats = R.PANEL.loc[test.row.to_numpy(), NEEDED].to_numpy(float)
    f = {n: np.full(shape, np.nan) for n in NEEDED}
    for j, n in enumerate(NEEDED):
        f[n][t_pos, s_pos, h_pos] = feats[:, j]
    return ts, out, flat, f


def skips(p, f, q):
    """Registered skip rules as (T, S, H) masks; q holds training-fold quantiles."""
    up = np.sign(p - .5)
    ratio = f["rv15"] / f["rv60"]
    side = np.where(p >= .5, 1., -1.)
    agree = (np.nan_to_num(np.sign(p - .5))[:, :, :, None] == np.nan_to_num(np.sign(p - .5))[:, :, None, :]).sum(axis=3)
    return {
        "H1_false_breakout": f["false_breakout"] != 0,
        "H2_unstable_regime": ratio > q["ratio90"],
        "H3_exhaustion_against": (np.sign(f["exhaustion"]) == side) & (np.abs(f["exhaustion"]) >= 5),
        "H4_reversal_against": (f["divergence"] != 0) & (np.sign(f["divergence"]) == -side),
        "H5_abnormal_volatility": (f["atr_rel"] > q["atr95"]) | (f["atr_rel"] < q["atr05"]),
        "H6_liquidity_drop": f["volume_ratio"] < q["vol10"],
        "H7_cross_market_conflict": np.sign(f["peer_roc5"]) == -up,
        "H8_flow_conflict": np.sign(f["delta5"]) == -up,
        "H9_multi_timeframe": agree < 8,
    }


def quantiles(oof, k):
    rows = np.unique(oof.loc[oof.fold <= k - 1, "row"].to_numpy())
    x = R.PANEL.loc[rows, ["rv15", "rv60", "atr_rel", "volume_ratio"]]
    ratio = (x.rv15 / x.rv60).replace([np.inf, -np.inf], np.nan)
    return {"ratio90": ratio.quantile(.9), "atr95": x.atr_rel.quantile(.95), "atr05": x.atr_rel.quantile(.05),
            "vol10": x.volume_ratio.quantile(.1)}


def run_fold(oof, k):
    test = M.meta_fold(oof, k)
    ts, c, flat, f = cubes(test)
    pflat = np.nan_to_num(c["pflat"])
    e2_block = ~(c["meta"] >= M.META_MIN)
    rules = skips(c["p"], f, quantiles(oof, k))
    out = {}
    for h in EXPIRIES:
        i = [HORIZONS.index(h)]
        out[f"rf|h{h}"] = R.simulate(ts, c["p"], c["y"], flat, pflat, i)
        out[f"E2|h{h}"] = R.simulate(ts, c["p"], c["y"], flat, pflat, i, conflict=e2_block)
        for name, skip in rules.items():
            out[f"{name}|h{h}"] = R.simulate(ts, c["p"], c["y"], flat, pflat, i, conflict=e2_block | skip)
        for thr in THRESHOLDS:
            out[f"tier{thr}|h{h}"] = R.simulate(ts, c["p"], c["y"], flat, pflat, i, conflict=~(c["meta"] >= thr))
    return out


def main(data, out_path, oof_path):
    t0 = time.time()
    R.PANEL = R.load_panel(data)
    if os.path.exists(oof_path):
        oof = pd.read_pickle(oof_path)
    else:
        with ProcessPoolExecutor(int(os.environ.get("WORKERS", "3"))) as pool:
            oof = pd.concat(pool.map(M.rf_fold, range(R.WF["folds"])), ignore_index=True)
        oof.to_pickle(oof_path + ".partial")
        os.replace(oof_path + ".partial", oof_path)
    trades = {}
    for k in range(M.FIRST_TEST_FOLD, R.WF["folds"]):
        for key, tl in run_fold(oof, k).items():
            trades.setdefault(key, []).extend(tl)
    n_tests = len(HYPOTHESES) * len(EXPIRIES)
    hyp = {}
    for h in EXPIRIES:
        base = R.trade_stats(trades[f"E2|h{h}"])
        hyp[f"h{h}"] = {"rf": R.trade_stats(trades[f"rf|h{h}"]), "E2": base}
        for name in HYPOTHESES:
            s = R.trade_stats(trades[f"{name}|h{h}"])
            holm = R.trade_stats(trades[f"{name}|h{h}"], adjustment=n_tests)["lower_bound"]
            s["holm_lower"] = holm
            s["passes"] = bool(s["trades"] and (s["net_per_trade"] or -9) > (base["net_per_trade"] or -9)
                               and s["trades"] >= .5 * base["trades"] and (holm or -1) > 0)
            hyp[f"h{h}"][name] = s
    tiers = {}
    for h in EXPIRIES:
        rows = []
        for thr in THRESHOLDS:
            s = R.trade_stats(trades[f"tier{thr}|h{h}"])
            lo, hi = wilson(s.get("wins", 0), s.get("wins", 0) + s.get("losses", 0))
            rows.append({"threshold": thr, "trades": s["trades"], "per_day": s["trades"] / max(s.get("days") or 1, 1),
                         "accuracy": s.get("accuracy"), "wilson_low": lo, "wilson_high": hi,
                         "net_per_trade": s.get("net_per_trade"), "lower_bound": s.get("lower_bound")})
        reached = {str(t): any(r["wilson_low"] is not None and r["wilson_low"] > t and r["trades"] >= 100 for r in rows)
                   for t in ACCURACY_TIERS["targets"]}
        tiers[f"h{h}"] = {"rows": rows, "reached": reached}
    doc = {"protocol": digest(), "seconds": round(time.time() - t0), "test_folds": [4, 5, 6, 7],
           "independent": False, "note": "development folds 4-7 were also used to select the stage 38 RF and E2",
           "hypotheses": hyp, "tiers": tiers,
           "nominated": [f"{n}|{h}" for h, v in hyp.items() for n, s in v.items() if isinstance(s, dict) and s.get("passes")]}
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=1, default=float)
    print(json.dumps({"nominated": doc["nominated"], "reached": {h: v["reached"] for h, v in tiers.items()},
                      "seconds": doc["seconds"]}))


if __name__ == "__main__":
    main(*sys.argv[1:4])
