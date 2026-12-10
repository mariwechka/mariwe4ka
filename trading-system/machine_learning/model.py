"""Experimental probability model: P(up), P(down), P(flat) over a fixed horizon.

Leakage controls:
* features at row t use only rows <= t (indicators are causal, tested);
* label uses close[t+h]; the last h rows are dropped (no label without the future);
* chronological train / validation / test split with an embargo gap of h rows between
  sets, so no label window straddles two sets;
* early stopping and calibration use the validation set only; the test set is touched
  once, for the report. Nothing is tuned on it.

A trained model is stored as a *candidate*. It is never used for trading until a user
approves it, and approval is refused unless it beats the class-prior baseline on test.
Order-book features are not included: there is no historical order book to train on.
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.calibration import CalibratedClassifierCV
from sklearn.frozen import FrozenEstimator
from sklearn.metrics import accuracy_score, log_loss

from indicators.ta import compute_all

log = logging.getLogger(__name__)

CLASSES = ("down", "flat", "up")   # label 0, 1, 2
FEATURES = ["ret1", "ret3", "ret12", "rsi", "macd_n", "bb_pct", "bb_width", "adx", "di_diff", "atr_pct",
            "volatility", "vol_z", "stoch_k", "d_ema21", "d_ema50", "d_vwap", "ema_spread", "hour"]


def make_features(df: pd.DataFrame) -> pd.DataFrame:
    x = df if "rsi" in df.columns else compute_all(df)
    c = x["close"]
    f = pd.DataFrame(index=x.index)
    f["ret1"] = c.pct_change()
    f["ret3"] = c.pct_change(3)
    f["ret12"] = c.pct_change(12)
    f["rsi"] = x["rsi"]
    f["macd_n"] = x["macd_hist"] / c
    f["bb_pct"] = x["bb_pct"]
    f["bb_width"] = x["bb_width"]
    f["adx"] = x["adx"]
    f["di_diff"] = x["plus_di"] - x["minus_di"]
    f["atr_pct"] = x["atr_pct"]
    f["volatility"] = x["volatility"]
    f["vol_z"] = x["vol_z"]
    f["stoch_k"] = x["stoch_k"]
    f["d_ema21"] = c / x["ema21"] - 1
    f["d_ema50"] = c / x["ema50"] - 1
    f["d_vwap"] = c / x["vwap"] - 1
    f["ema_spread"] = x["ema21"] / x["ema50"] - 1
    f["hour"] = x.index.hour
    return f


def make_labels(df: pd.DataFrame, horizon: int, k_atr: float = 0.5) -> pd.Series:
    x = df if "atr_pct" in df.columns else compute_all(df)
    fwd = x["close"].shift(-horizon) / x["close"] - 1          # uses the future: labels only
    thr = k_atr * x["atr_pct"]
    y = pd.Series(1, index=x.index, dtype="float")
    y[fwd > thr] = 2
    y[fwd < -thr] = 0
    y[fwd.isna() | thr.isna()] = np.nan
    return y


def chrono_split(n: int, horizon: int, train: float = 0.6, val: float = 0.2) -> tuple[slice, slice, slice]:
    a, b = int(n * train), int(n * (train + val))
    return slice(0, a - horizon), slice(a, b - horizon), slice(b, n)


def ece(probs: np.ndarray, y: np.ndarray, bins: int = 10) -> tuple[float, list[dict]]:
    """Expected calibration error on the top-class confidence, plus the reliability table."""
    conf, pred = probs.max(1), probs.argmax(1)
    edges = np.linspace(0, 1, bins + 1)
    err, table = 0.0, []
    for lo, hi in zip(edges[:-1], edges[1:]):
        m = (conf > lo) & (conf <= hi)
        if m.sum() == 0:
            continue
        acc, cf = float((pred[m] == y[m]).mean()), float(conf[m].mean())
        err += m.mean() * abs(acc - cf)
        table.append({"bin": f"{lo:.1f}-{hi:.1f}", "n": int(m.sum()), "confidence": round(cf, 3), "accuracy": round(acc, 3)})
    return float(err), table


def _new_model():
    try:
        from lightgbm import LGBMClassifier
        return LGBMClassifier(n_estimators=400, learning_rate=0.03, num_leaves=15, min_child_samples=50,
                              subsample=0.8, subsample_freq=1, colsample_bytree=0.8, reg_lambda=1.0, verbose=-1), "lightgbm"
    except ImportError:  # pragma: no cover
        from sklearn.ensemble import HistGradientBoostingClassifier
        return HistGradientBoostingClassifier(max_iter=300, learning_rate=0.03, early_stopping=False), "sklearn_hgb"


def trade_eval(p: np.ndarray, fwd: np.ndarray, cost: float, horizon: int, margin: float | None = None) -> dict:
    """Cost-aware check of a probability forecast: go long when p_up - p_down > margin, short when
    < -margin, hold `horizon` bars, non-overlapping trades, round-trip `cost` deducted.
    Without `margin` it is chosen on THIS data (use only on validation, then pass it to the test)."""
    edge = p[:, 2] - p[:, 0]

    def run(m: float) -> np.ndarray:
        rets, i = [], 0
        while i < len(edge):
            if abs(edge[i]) > m and np.isfinite(fwd[i]):
                rets.append(np.sign(edge[i]) * fwd[i] - cost)
                i += horizon
            else:
                i += 1
        return np.array(rets)

    if margin is None:
        best = (-np.inf, 0.5)
        for m in np.quantile(np.abs(edge), [0.5, 0.7, 0.8, 0.9, 0.95, 0.98]):
            r = run(m)
            if len(r) >= 30 and r.mean() > best[0]:
                best = (r.mean(), float(m))
        margin = best[1]
    r = run(margin)
    from research.stats import bootstrap_mean
    b = bootstrap_mean(r, n=2000) if len(r) >= 5 else {"lo": float("nan"), "hi": float("nan"), "p": 1.0}
    return {"margin": float(margin), "trades": int(len(r)), "mean_net": float(r.mean()) if len(r) else 0.0,
            "total_net": float(np.prod(1 + r) - 1) if len(r) else 0.0, "win_rate": float((r > 0).mean()) if len(r) else 0.0,
            "ci_lo": b["lo"], "ci_hi": b["hi"], "p": b["p"]}


@dataclass
class TrainResult:
    path: str
    metrics: dict


def train(df: pd.DataFrame, horizon: int, out_dir: str, name: str, k_atr: float = 0.5,
          cost_round_trip: float = 0.0016) -> TrainResult:
    feats = make_features(df)
    y = make_labels(df, horizon, k_atr)
    data = feats.join(y.rename("y")).dropna()
    if len(data) < 600:
        raise ValueError(f"need at least 600 labelled rows, have {len(data)}")
    tr, va, te = chrono_split(len(data), horizon)
    X, Y = data[FEATURES].to_numpy(), data["y"].astype(int).to_numpy()
    model, kind = _new_model()
    if kind == "lightgbm":
        import lightgbm as lgb
        model.fit(X[tr], Y[tr], eval_set=[(X[va], Y[va])], callbacks=[lgb.early_stopping(30, verbose=False)])
    else:
        model.fit(X[tr], Y[tr])
    cal = CalibratedClassifierCV(FrozenEstimator(model), method="sigmoid").fit(X[va], Y[va])

    prior = np.bincount(Y[tr], minlength=3) / len(Y[tr])
    def report(sl: slice, m) -> dict:
        p = m.predict_proba(X[sl])
        e, table = ece(p, Y[sl])
        base = np.tile(prior, (len(Y[sl]), 1))
        return {"n": int(len(Y[sl])), "logloss": float(log_loss(Y[sl], p, labels=[0, 1, 2])),
                "baseline_logloss": float(log_loss(Y[sl], base, labels=[0, 1, 2])),
                "accuracy": float(accuracy_score(Y[sl], p.argmax(1))),
                "baseline_accuracy": float((Y[sl] == prior.argmax()).mean()),
                "brier": float(np.mean(np.sum((p - np.eye(3)[Y[sl]]) ** 2, axis=1))), "ece": e, "reliability": table}

    m_train, m_val, m_test = report(tr, model), report(va, cal), report(te, cal)
    # statistical fit is not enough: the forecast must also make money after costs on unseen data
    fwd = (df["close"].shift(-horizon) / df["close"] - 1).reindex(data.index).to_numpy()
    tv = trade_eval(cal.predict_proba(X[va]), fwd[va], cost_round_trip, horizon)
    m_test["trading"] = trade_eval(cal.predict_proba(X[te]), fwd[te], cost_round_trip, horizon, margin=tv["margin"])
    passes = (m_test["logloss"] < m_test["baseline_logloss"] and m_test["ece"] < 0.1
              and m_test["trading"]["trades"] >= 30 and m_test["trading"]["ci_lo"] > 0)
    metrics = {
        "kind": kind, "horizon": horizon, "k_atr": k_atr, "features": FEATURES, "class_prior": prior.tolist(),
        "rows": len(data), "period": [str(data.index[0]), str(data.index[-1])],
        "test_period": [str(data.index[te][0]), str(data.index[te][-1])],
        "train": {k: v for k, v in m_train.items() if k != "reliability"}, "validation": m_val, "test": m_test,
        "overfit_gap": m_val["logloss"] - m_train["logloss"],
        "passes": bool(passes),
        "verdict": ("beats class-prior baseline on unseen test data" if passes
                    else "does NOT beat the naive baseline after costs on test data (or is miscalibrated): not usable"),
    }
    Path(out_dir).mkdir(parents=True, exist_ok=True)
    path = str(Path(out_dir) / f"{name}.joblib")
    joblib.dump({"model": cal, "features": FEATURES, "horizon": horizon}, path)
    return TrainResult(path, metrics)


class Predictor:
    def __init__(self, path: str) -> None:
        d = joblib.load(path)
        self.model, self.features, self.horizon = d["model"], d["features"], d["horizon"]

    def predict(self, df_with_indicators: pd.DataFrame) -> dict | None:
        f = make_features(df_with_indicators)[self.features].iloc[[-1]]
        if f.isna().any().any():
            return None
        p = self.model.predict_proba(f.to_numpy())[0]
        ent = -sum(v * math.log(v) for v in p if v > 0) / math.log(3)
        return {"p_down": float(p[0]), "p_flat": float(p[1]), "p_up": float(p[2]), "horizon": self.horizon,
                "uncertainty": float(ent)}
