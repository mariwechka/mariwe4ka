"""E3/E4 pipeline, prepared in stage 43 (protocol40 MICRO_REQUIREMENTS unchanged: 14 days, coverage >= 95 %,
stale books <= 1 %, at most 3 days with gaps > 60 s).

  completeness  per symbol and UTC day: seconds recorded, stale share, longest gap
  status        readiness, days left, leakage probe, whether training may start
  dataset       stage 38 minute features + minute microstructure aggregates of the same closed minute, stage 38 labels
  splits        chronological train / calibration / test with purge (horizon) and 30-minute embargo
  train         refuses (NotReady) before readiness; then E3 (RF, stage 38 + micro features), the RF control on the same
                rows without micro features, the frozen stage 38 bundle as reference, and E4 (E3 + meta filter fitted on
                the calibration segment); fixed seeds, data and parameter hashes in the result
"""
import hashlib
import json
import sqlite3

import numpy as np
import pandas as pd

from research.predictive import micro_models as MM
from research.predictive.features import ALL_FEATURES, MINUTE, build, labels
from research.predictive.protocol40 import MICRO_REQUIREMENTS as REQ

SPLIT = {"train": .6, "calibration": .15, "test": .25, "embargo_minutes": 30, "seed": 38, "horizon": 6,
         "rf": {"n_estimators": 300, "min_samples_leaf": 50, "max_features": "sqrt", "n_jobs": 2}}
MICRO_COLS = REQ["features"]
PAYOUT = 1.85


def completeness(path):
    with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as db:
        rows = db.execute("""SELECT symbol, sec/86400 AS d, COUNT(*), COUNT(bid),
                             COUNT(*) FILTER (WHERE bid IS NOT NULL AND book_lag_ms>5000), MIN(sec), MAX(sec)
                             FROM seconds GROUP BY symbol, d ORDER BY symbol, d""").fetchall()
    return [{"symbol": s, "day": int(d), "seconds": n, "book_seconds": books, "coverage": round(books / 86400, 4),
             "stale_share": round(stale / books, 4) if books else None, "first": lo, "last": hi}
            for s, d, n, books, stale, lo, hi in rows]


def leakage_probe(path, symbol, minute_s):
    """A minute row must not change when later seconds are removed: build it with and without the future."""
    full = MM.minute_features(path, symbol, minute_s - 600, minute_s + 600)
    cut = MM.minute_features(path, symbol, minute_s - 600, minute_s + 60)
    if minute_s not in full.index or minute_s not in cut.index:
        return None
    a, b = full.loc[minute_s].to_numpy(float), cut.loc[minute_s].to_numpy(float)
    return bool(np.allclose(a, b, equal_nan=True))


def status(path, now_s):
    r = MM.readiness(path, now_s)
    days = [v.get("days", 0) for v in r["symbols"].values()]
    probe = None
    try:
        with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as db:
            last = db.execute("SELECT MAX(sec) FROM seconds WHERE symbol='BTC-USDT'").fetchone()[0]
        probe = leakage_probe(path, "BTC-USDT", (last - 1800) // 60 * 60) if last else None
    except Exception as exc:  # the probe is a check, never a reason to stop the agent
        probe = f"error: {exc!r}"[:100]
    return {"ready": r["ready"], "required_days": REQ["days"], "symbols": r["symbols"],
            "days_left": max(0., REQ["days"] - min(days)) if days else REQ["days"], "leakage_probe_ok": probe,
            "train_allowed": r["ready"], "stream_quality": r["stream_quality"],
            "rule": "no E3/E4 fit before every symbol is ready; the 14-day minimum is not shortened"}


def dataset(okx_frames, micro_path, horizon=SPLIT["horizon"]):
    """Rows: closed minute ts of each symbol with stage 38 features, micro aggregates of that same minute, label."""
    feats = build(okx_frames)
    out = []
    for sym, f in feats.items():
        mx = MM.minute_features(micro_path, sym)
        if mx.empty:
            continue
        mx.index = (mx.index * 1000).astype("int64")  # minute start in ms, the same stamp as the stage 38 bar
        y, flat = labels(okx_frames[sym].set_index("ts").reindex(f.index), horizon)
        df = f[ALL_FEATURES].join(mx[MICRO_COLS], how="inner")
        df["y"] = y.reindex(df.index)
        df["symbol"] = sym
        out.append(df[df["y"].notna()])
    return pd.concat(out).sort_index() if out else pd.DataFrame()


def splits(index_ms, horizon=SPLIT["horizon"]):
    """Chronological segments by time; rows within horizon + embargo minutes of the next segment's start are purged."""
    t = np.asarray(index_ms)
    lo, hi = t.min(), t.max()
    c1 = lo + (hi - lo) * SPLIT["train"]
    c2 = c1 + (hi - lo) * SPLIT["calibration"]
    gap = (horizon + 1 + SPLIT["embargo_minutes"]) * MINUTE
    return t < c1 - gap, (t >= c1) & (t < c2 - gap), t >= c2


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()[:16]


def _score(p, y, keep=None):
    keep = np.ones(len(y), bool) if keep is None else keep
    d = (p >= .5).astype(int)
    hit = (d == y)[keep]
    return {"n": int(keep.sum()), "accuracy": float(hit.mean()) if keep.any() else None,
            "net_units": float(np.sum(np.where(hit, PAYOUT - 1, -1.))) if keep.any() else 0.}


def train(okx_frames, micro_path, now_s, bundle_path=None):
    state = MM.readiness(micro_path, now_s)
    if not state["ready"]:
        raise MM.NotReady(f"E3/E4 need {REQ['days']} days of order-book data: " +
                          ", ".join(f"{s} {v['days']} d" for s, v in state["symbols"].items()))
    from sklearn.ensemble import RandomForestClassifier
    from sklearn.linear_model import LogisticRegression
    df = dataset(okx_frames, micro_path)
    df = df.dropna(subset=ALL_FEATURES + MICRO_COLS)
    tr, ca, te = splits(df.index.to_numpy())
    y = df["y"].to_numpy(int)
    rf = lambda: RandomForestClassifier(random_state=SPLIT["seed"], **SPLIT["rf"])
    e3 = rf().fit(df[tr][ALL_FEATURES + MICRO_COLS], y[tr])
    ctl = rf().fit(df[tr][ALL_FEATURES], y[tr])
    p3 = e3.predict_proba(df[ALL_FEATURES + MICRO_COLS])[:, 1]
    pc = ctl.predict_proba(df[ALL_FEATURES])[:, 1]
    meta_x = np.column_stack([np.abs(p3 - .5), df[MICRO_COLS].to_numpy()])
    meta = LogisticRegression(max_iter=1000).fit(meta_x[ca], ((p3[ca] >= .5) == y[ca]).astype(int))
    keep4 = meta.predict_proba(meta_x)[:, 1] >= .5
    res = {"rows": {"train": int(tr.sum()), "calibration": int(ca.sum()), "test": int(te.sum())},
           "data_hash": digest([df.index.min(), df.index.max(), len(df), float(df[MICRO_COLS].sum().sum())]),
           "params_hash": digest(SPLIT), "E3": _score(p3[te], y[te]), "control_rf_same_rows": _score(pc[te], y[te]),
           "E4": _score(p3[te], y[te], keep4[te]),
           "note": "test segment scored once; admission still needs the stage 40 criteria and the owner's decision"}
    if bundle_path:
        from research.predictive.bundle import Predictor
        pred = Predictor.load(bundle_path)
        fz = [((pred.predict(r, s).get(SPLIT["horizon"]) or {}).get("p_up")) for r, s in
              zip(df[te][ALL_FEATURES].to_dict("records"), df[te]["symbol"])]
        ok = np.array([p is not None for p in fz])
        res["frozen_stage38_bundle"] = _score(np.array([p or .5 for p in fz]), y[te], ok)
    return res


def _selfcheck():
    t = np.arange(0, 1000) * MINUTE
    a, b, c = splits(t)
    assert not (a & b).any() and not (b & c).any() and a.sum() > 500 and c.sum() > 200
    assert t[a].max() + (SPLIT["horizon"] + SPLIT["embargo_minutes"]) * MINUTE < t[b].min()


_selfcheck()
