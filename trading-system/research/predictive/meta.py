"""Experiment E2 (protocol39): meta-labeling filter on out-of-fold RF predictions.

First stage: the stage 38 RF, refit per walk-forward fold exactly as in research.py; its calibrated test-window
predictions are out of fold. Second stage: LightGBM predicts whether the RF direction is right. For test fold k
(4..7) it is trained on the RF test windows of folds 0..k-2 and Platt-calibrated on fold k-1, so it never sees
fold k. Run: python -m research.predictive.meta DATA OUT.json
"""
import json
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor

import numpy as np
import pandas as pd

from research.predictive import research as R
from research.predictive.features import ALL_FEATURES, HORIZONS
from research.predictive.protocol39 import digest

META_MIN = .5505
FIRST_TEST_FOLD = 4


def rf_fold(fold):
    panel = R.PANEL
    start = int(panel.ts.min()) // R.DAY * R.DAY + R.DAY
    tr_span, ca_span, te_span = R.windows(start, fold)
    tr = R.rows(panel, tr_span, R.WF["train_every_nth_minute"])
    ca = R.rows(panel, ca_span)
    te = R.rows(panel, te_span, embargo=False)
    tef = panel.loc[te]
    parts = []
    for h in HORIZONS:
        trf = panel.loc[tr]
        pflat = {s: float(trf.loc[(trf.symbol == s) & (trf[f"y{h}"].notna() | trf[f"flat{h}"]), f"flat{h}"].mean())
                 for s in R.SYMBOLS}
        p, *_ = R.fit_predict("random_forest", panel, tr, ca, te, h)
        parts.append(pd.DataFrame({"row": te, "ts": tef.ts.to_numpy(), "symbol": tef.symbol.to_numpy(), "h": h, "p": p,
                                   "y": tef[f"y{h}"].to_numpy(float), "flat": tef[f"flat{h}"].to_numpy(bool),
                                   "pflat": tef.symbol.map(pflat).to_numpy(), "fold": fold}))
    return pd.concat(parts, ignore_index=True)


def meta_matrix(oof):
    x = R.PANEL.loc[oof.row.to_numpy(), ALL_FEATURES].to_numpy(np.float32)
    extra = np.c_[oof.p.to_numpy(), np.abs(oof.p.to_numpy() - .5), oof.h.to_numpy()].astype(np.float32)
    return np.c_[x, extra]


def right(oof):
    return ((oof.p >= .5) == (oof.y == 1)).astype(float).where(oof.y.notna())


def fit_meta(oof, fit_mask, cal_mask):
    from lightgbm import LGBMClassifier
    fit = oof[fit_mask & oof.y.notna() & oof.p.notna() & ((oof.ts // R.MINUTE) % 5 == 0)]
    cal = oof[cal_mask & oof.y.notna() & oof.p.notna()]
    model = LGBMClassifier(n_estimators=200, max_depth=4, num_leaves=15, min_child_samples=500, learning_rate=.05,
                           subsample=.8, subsample_freq=1, colsample_bytree=.8, verbosity=-1, random_state=39, n_jobs=2)
    model.fit(meta_matrix(fit), right(fit).to_numpy(int))
    return model, R.platt(model.predict_proba(meta_matrix(cal))[:, 1], right(cal).to_numpy(int))


def meta_fold(oof, k):
    model, ab = fit_meta(oof, oof.fold <= k - 2, oof.fold == k - 1)
    test = oof[oof.fold == k].copy()
    ok = test.p.notna().to_numpy()
    test["meta"] = np.nan
    test.loc[ok, "meta"] = R.apply_platt(model.predict_proba(meta_matrix(test[ok]))[:, 1], ab)
    return test


def policies(test):
    """Trades of RF alone and RF + meta filter on the same rows, per registered policy."""
    ts = np.sort(test.ts.unique())
    t_pos = np.searchsorted(ts, test.ts.to_numpy())
    s_pos = test.symbol.map({s: i for i, s in enumerate(R.SYMBOLS)}).to_numpy()
    h_pos = test.h.map({h: i for i, h in enumerate(HORIZONS)}).to_numpy()
    shape = (len(ts), len(R.SYMBOLS), len(HORIZONS))
    cube = {k: np.full(shape, np.nan) for k in ("p", "y", "meta", "pflat")}
    for k in cube:
        cube[k][t_pos, s_pos, h_pos] = test[k].to_numpy(float)
    flat = np.zeros(shape, bool)
    flat[t_pos, s_pos, h_pos] = test.flat.to_numpy(bool)
    pflat = np.nan_to_num(cube["pflat"])
    block = ~(cube["meta"] >= META_MIN)
    out = {}
    for name, allowed in [("adaptive", list(range(len(HORIZONS))))] + [(f"h{h}", [i]) for i, h in enumerate(HORIZONS)]:
        out[f"rf|{name}"] = R.simulate(ts, cube["p"], cube["y"], flat, pflat, allowed)
        out[f"meta|{name}"] = R.simulate(ts, cube["p"], cube["y"], flat, pflat, allowed, conflict=block)
    return out


def export_bundle(oof, nominated, path):
    """Shadow forward test of E2: meta model fitted on folds 0-6, calibrated on fold 7 (all before the holdout)."""
    model, ab = fit_meta(oof, oof.fold <= R.WF["folds"] - 2, oof.fold == R.WF["folds"] - 1)
    doc = {"version": f"growth-v1-meta-{digest()}", "status": "research", "threshold": META_MIN,
           "horizons": [int(k[1:]) for k in nominated], "features": list(ALL_FEATURES) + ["p", "p_margin", "h"],
           "platt": list(ab), "lightgbm": model.booster_.model_to_string()}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(doc, f)


def main(data, out, bundle=None):
    t0 = time.time()
    R.PANEL = R.load_panel(data)
    with ProcessPoolExecutor(int(os.environ.get("WORKERS", "4"))) as pool:
        oof = pd.concat(pool.map(rf_fold, range(R.WF["folds"])), ignore_index=True)
    trades = {}
    calibration = []
    for k in range(FIRST_TEST_FOLD, R.WF["folds"]):
        test = meta_fold(oof, k)
        m = test[test.meta.notna() & test.y.notna()]
        calibration.append({"fold": k, "n": len(m), "mean_meta": float(m.meta.mean()),
                            "observed_right": float(right(m).mean())})
        for key, tl in policies(test).items():
            trades.setdefault(key, []).extend(tl)
    keys = sorted({k.split("|")[1] for k in trades})
    stats = {k: R.trade_stats(v) for k, v in trades.items()}
    holm = {k: R.trade_stats(trades[f"meta|{k}"], adjustment=len(keys)) for k in keys}
    verdict = {k: {"rf": stats[f"rf|{k}"], "meta": stats[f"meta|{k}"], "meta_holm_lower": holm[k]["lower_bound"],
                   "passes": bool((stats[f"meta|{k}"].get("net_per_trade") or -9) > (stats[f"rf|{k}"].get("net_per_trade") or -9)
                                  and (holm[k]["lower_bound"] or -1) > 0 and stats[f"meta|{k}"]["trades"] > 0)}
               for k in keys}
    doc = {"protocol": digest(), "seconds": round(time.time() - t0), "test_folds": list(range(FIRST_TEST_FOLD, R.WF["folds"])),
           "calibration": calibration, "policies": verdict,
           "nominated_for_forward_test": [k for k, v in verdict.items() if v["passes"]]}
    with open(out, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=1, default=float)
    if bundle and doc["nominated_for_forward_test"]:
        export_bundle(oof, [k for k in doc["nominated_for_forward_test"] if k.startswith("h")], bundle)
    print(json.dumps({k: (v["rf"].get("net_per_trade"), v["meta"].get("net_per_trade"), v["meta"].get("trades"),
                          v["meta_holm_lower"], v["passes"]) for k, v in verdict.items()}, default=float, indent=0))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None)
