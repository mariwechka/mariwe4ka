"""Stage 41 Execution Intelligence (protocol ai41-v1, section "execution").

Predicts whether a laboratory bet gets both its entry and its settlement tick, from what the scan stored at the
decision moment. Chronological split: fit on the earlier 60%, score the later 40% once.
    python -m research.predictive.x41 FIXED_TIME_COPY OUT.json
"""
import json
import math
import sqlite3
import sys
from datetime import datetime, timezone

import numpy as np

from research.predictive.void40 import EXEC_RECAL, SYSTEM, execution_probability

SYMBOLS = ("BTC-USDT", "ETH-USDT", "SOL-USDT")
FEATURES = ["log_rate15", "spread_bp", "log_depth", "quote_lag_ms", "realized_vol", "atr_pct", "hour_sin", "hour_cos",
            "weekend", "minutes", "sym_eth", "sym_sol"]


def rows(path):
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    out = []
    for r in db.execute("""SELECT b.symbol, b.decision_ms, b.minutes, b.direction, b.state, b.outcome, b.void_reason,
            b.stake, b.pnl, s.data FROM lab_bets b JOIN lab_scans s ON s.symbol=b.symbol AND s.issued_ms=b.decision_ms
            WHERE b.state IN ('closed','skipped') ORDER BY b.decision_ms"""):
        if r["outcome"] in SYSTEM or (r["void_reason"] or "") in SYSTEM:
            continue
        data = json.loads(r["data"])
        micro, tech = data.get("micro") or {}, data.get("technical") or {}
        t = datetime.fromtimestamp(r["decision_ms"] / 1000, timezone.utc)
        rate = (micro.get("trades_15s") or 0) / 15
        f = {"log_rate15": math.log1p(rate), "spread_bp": (micro.get("spread") or np.nan) * 1e4,
             "log_depth": math.log1p(micro.get("depth_quote") or 0), "quote_lag_ms": micro.get("quote_lag_ms", np.nan),
             "realized_vol": micro.get("realized_vol", np.nan), "atr_pct": tech.get("atr_pct", np.nan),
             "hour_sin": math.sin(2 * math.pi * t.hour / 24), "hour_cos": math.cos(2 * math.pi * t.hour / 24),
             "weekend": float(t.weekday() >= 5), "minutes": float(r["minutes"]),
             "sym_eth": float(r["symbol"] == "ETH-USDT"), "sym_sol": float(r["symbol"] == "SOL-USDT")}
        executed = r["state"] == "closed" and r["outcome"] in ("UP", "DOWN", "FLAT")
        win = None
        if executed and r["outcome"] != "FLAT":
            win = float(r["outcome"] == r["direction"])
        out.append({"ms": r["decision_ms"], "symbol": r["symbol"], "hour": t.hour, "x": f, "rate": rate,
                    "executed": float(executed), "win": win,
                    "net": (r["pnl"] / r["stake"]) if executed and r["stake"] else 0.})
    return out


def scores(p, y):
    p = np.clip(p, 1e-6, 1 - 1e-6)
    bins = np.minimum((p * 10).astype(int), 9)
    rel = [{"bin": b / 10, "n": int((bins == b).sum()), "predicted": float(p[bins == b].mean()),
            "observed": float(y[bins == b].mean())} for b in range(10) if (bins == b).sum() >= 20]
    from sklearn.metrics import roc_auc_score
    return {"brier": float(((p - y) ** 2).mean()), "logloss": float(-(y * np.log(p) + (1 - y) * np.log(1 - p)).mean()),
            "auc": float(roc_auc_score(y, p)) if 0 < y.mean() < 1 else None,
            "ece": float(sum(abs(r["predicted"] - r["observed"]) * r["n"] for r in rel) / len(y)), "reliability": rel}


def selection(p, y, net, hours):
    out = {}
    for thr in (.4, .5, .6):
        keep = p >= thr
        out[str(thr)] = {"kept_share": float(keep.mean()),
                         "false_rejection_rate": float((~keep & (y == 1)).sum() / max((y == 1).sum(), 1)),
                         "failure_share_kept": float(1 - y[keep].mean()) if keep.any() else None,
                         "failure_share_rejected": float(1 - y[~keep].mean()) if (~keep).any() else None,
                         "net_units_kept": float(net[keep].sum()), "net_units_rejected": float(net[~keep].sum()),
                         "net_per_hour_kept": float(net[keep].sum() / hours)}
    return out


def wilson(k, n, z=1.96):
    if not n:
        return None
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return [round(c - h, 4), round(c + h, 4)]


def main(path, out):
    from lightgbm import LGBMClassifier
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler
    data = rows(path)
    X = np.array([[r["x"][k] for k in FEATURES] for r in data], float)
    y = np.array([r["executed"] for r in data])
    net = np.array([r["net"] for r in data])
    cut = int(len(data) * .6)
    tr, te = slice(0, cut), slice(cut, None)
    med = np.nanmedian(X[tr], 0)
    Xf = np.where(np.isfinite(X), X, med)
    hours = (data[-1]["ms"] - data[cut]["ms"]) / 3.6e6
    preds = {"constant": np.full(len(data) - cut, y[tr].mean()),
             "eqp_stage40": np.array([execution_probability(r["rate"], *EXEC_RECAL) or y[tr].mean() for r in data[cut:]])}
    x1 = make_pipeline(StandardScaler(), LogisticRegression(C=1., max_iter=1000)).fit(Xf[tr], y[tr])
    preds["x1_logistic"] = x1.predict_proba(Xf[te])[:, 1]
    x2 = LGBMClassifier(n_estimators=200, num_leaves=15, learning_rate=.05, min_child_samples=50, verbosity=-1,
                        random_state=41).fit(Xf[tr], y[tr])
    preds["x2_lightgbm"] = x2.predict_proba(Xf[te])[:, 1]
    result = {"rows": len(data), "train": cut, "test": len(data) - cut,
              "train_period_ms": [data[0]["ms"], data[cut - 1]["ms"]], "test_period_ms": [data[cut]["ms"], data[-1]["ms"]],
              "executed_share_train": float(y[tr].mean()), "executed_share_test": float(y[te].mean()),
              "models": {m: {**scores(p, y[te]), "selection": selection(p, y[te], net[te], hours)}
                         for m, p in preds.items()},
              "x1_coefficients": dict(zip(FEATURES, map(float, x1[-1].coef_[0]))),
              "x2_importance": dict(zip(FEATURES, map(int, x2.feature_importances_)))}
    # joint: is winning (given execution) related to P(execute)?
    best = min(("x1_logistic", "x2_lightgbm"), key=lambda m: result["models"][m]["brier"])
    p = preds[best]
    dec = [(p[i], r["win"]) for i, r in enumerate(data[cut:]) if r["win"] is not None]
    pe = np.array([a for a, _ in dec])
    w = np.array([b for _, b in dec])
    q = np.quantile(pe, [1 / 3, 2 / 3]) if len(pe) else [0, 0]
    terc = np.digitize(pe, q)
    rng = np.random.default_rng(41)
    obs = float(np.corrcoef(pe, w)[0, 1]) if len(w) > 2 else None
    perm = np.array([np.corrcoef(pe, rng.permutation(w))[0, 1] for _ in range(5000)]) if obs is not None else None
    result["joint"] = {"model": best, "decisive_executed_test": int(len(w)),
                       "win_rate_by_p_execute_tercile": [{"tercile": k, "n": int((terc == k).sum()),
                                                          "win_rate": float(w[terc == k].mean()) if (terc == k).any() else None,
                                                          "wilson95": wilson(int(w[terc == k].sum()), int((terc == k).sum()))}
                                                         for k in range(3)],
                       "correlation": obs, "permutation_p_two_sided": float((np.abs(perm) >= abs(obs)).mean())
                       if obs is not None else None}
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(result, fh, indent=1)
    return result


if __name__ == "__main__":
    r = main(sys.argv[1], sys.argv[2])
    print(json.dumps({m: {k: v for k, v in s.items() if k != "reliability"} for m, s in r["models"].items()}, indent=1))
    print(json.dumps(r["joint"], indent=1))
