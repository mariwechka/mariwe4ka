"""Model comparison study: Logistic Regression, Random Forest, XGBoost, LightGBM, CatBoost,
Gaussian HMM and an averaging ensemble against naive baselines.

Same leakage rules as machine_learning/model.py: chronological 60/20/20 split with an embargo of
`horizon` bars between parts, calibration fitted on validation only, test touched once.
A model is useful only if, on the TEST part, it (a) beats the class-prior log-loss, (b) is calibrated
(ECE < 0.1) and (c) its trades make money after costs with a bootstrap CI above zero.
"""
from __future__ import annotations

import logging
import time
import warnings

import numpy as np
import pandas as pd
from sklearn.calibration import CalibratedClassifierCV
from sklearn.ensemble import RandomForestClassifier
from sklearn.frozen import FrozenEstimator
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import log_loss
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from machine_learning.model import FEATURES, chrono_split, ece, make_features, make_labels, trade_eval
from research.data import load
from research.engine import costs_for

log = logging.getLogger("research.ml")
HORIZON = {"5m": 12, "15m": 8, "30m": 6, "1h": 4, "4h": 3}


def _models(seed: int = 0) -> dict:
    import lightgbm as lgb
    import xgboost as xgb
    from catboost import CatBoostClassifier
    return {
        "logistic_regression": make_pipeline(StandardScaler(), LogisticRegression(C=0.1, max_iter=500)),
        "random_forest": RandomForestClassifier(n_estimators=200, max_depth=6, min_samples_leaf=200, n_jobs=2, random_state=seed),
        "xgboost": xgb.XGBClassifier(n_estimators=300, max_depth=3, learning_rate=0.03, subsample=0.8, colsample_bytree=0.8,
                                     min_child_weight=50, n_jobs=2, random_state=seed, verbosity=0),
        "lightgbm": lgb.LGBMClassifier(n_estimators=300, learning_rate=0.03, num_leaves=15, min_child_samples=200,
                                       subsample=0.8, subsample_freq=1, colsample_bytree=0.8, verbose=-1, random_state=seed),
        "catboost": CatBoostClassifier(iterations=300, depth=4, learning_rate=0.05, verbose=0, random_seed=seed, thread_count=2, allow_writing_files=False),
    }


def _hmm_probs(Xtr: np.ndarray, ytr: np.ndarray, Xall: np.ndarray, n_states: int = 3, seed: int = 0) -> np.ndarray:
    """Gaussian HMM fitted on train; CAUSAL forward filtering (no smoothing, which would use the future);
    class probabilities = filtered state posterior x P(class | state) estimated on train."""
    from hmmlearn.hmm import GaussianHMM
    m = GaussianHMM(n_components=n_states, covariance_type="full", n_iter=100, random_state=seed).fit(Xtr)
    ll = m._compute_log_likelihood(Xall)
    alpha = np.zeros_like(ll)
    prev = np.log(m.startprob_ + 1e-300)
    logA = np.log(m.transmat_ + 1e-300)
    for t in range(len(ll)):
        a = (prev if t == 0 else np.logaddexp.reduce(alpha[t - 1][:, None] + logA, axis=0)) + ll[t]
        alpha[t] = a - np.logaddexp.reduce(a)
    post = np.exp(alpha)
    ntr = len(Xtr)
    emis = np.vstack([np.bincount(ytr, weights=post[:ntr, s], minlength=3) + 1 for s in range(n_states)])
    emis /= emis.sum(axis=1, keepdims=True)
    return post @ emis


def study_market(df: pd.DataFrame, symbol: str, tf: str) -> dict:
    t0 = time.time()
    h = HORIZON.get(tf, 4)
    df = df.set_index(pd.to_datetime(df["ts"], unit="ms", utc=True))
    feats = make_features(df)
    y = make_labels(df, h)
    fwd = (df["close"].shift(-h) / df["close"] - 1).rename("fwd")
    data = feats.join(y.rename("y")).join(fwd).dropna()
    tr, va, te = chrono_split(len(data), h)
    X, Y, F = data[FEATURES].to_numpy(), data["y"].astype(int).to_numpy(), data["fwd"].to_numpy()
    prior = np.bincount(Y[tr], minlength=3) / len(Y[tr])
    cost = 2 * costs_for(symbol).per_side()
    res = {"symbol": symbol, "tf": tf, "horizon": h, "rows": len(data), "round_trip_cost": cost,
           "test_period": [str(data.index[te][0]), str(data.index[te][-1])], "models": {}}

    def evaluate(name: str, p_val: np.ndarray, p_test: np.ndarray, extra: dict | None = None) -> None:
        e, _ = ece(p_test, Y[te])
        tv = trade_eval(p_val, F[va], cost, h)          # margin chosen on validation
        tt = trade_eval(p_test, F[te], cost, h, margin=tv["margin"])
        ok = (log_loss(Y[te], p_test, labels=[0, 1, 2]) < res["baseline"]["logloss"] and e < 0.1
              and tt["trades"] >= 30 and tt["ci_lo"] > 0)
        res["models"][name] = {"logloss": float(log_loss(Y[te], p_test, labels=[0, 1, 2])), "ece": e,
                               "accuracy": float((p_test.argmax(1) == Y[te]).mean()),
                               "brier": float(np.mean(np.sum((p_test - np.eye(3)[Y[te]]) ** 2, axis=1))),
                               "trading_validation": tv, "trading_test": tt, "passes": bool(ok), **(extra or {})}

    base = np.tile(prior, (len(Y[te]), 1))
    res["baseline"] = {"logloss": float(log_loss(Y[te], base, labels=[0, 1, 2])), "accuracy": float((Y[te] == prior.argmax()).mean())}
    # persistence baseline: last move direction predicts the next (probabilities from train frequencies)
    sgn = np.sign(data["ret1"].to_numpy()).astype(int) + 1
    cond = np.vstack([np.bincount(Y[tr][sgn[tr] == s], minlength=3) + 1 for s in range(3)]).astype(float)
    cond /= cond.sum(1, keepdims=True)
    evaluate("baseline_persistence", cond[sgn[va]], cond[sgn[te]])

    members = {}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        for name, m in _models().items():
            m.fit(X[tr], Y[tr])
            cal = CalibratedClassifierCV(FrozenEstimator(m), method="sigmoid").fit(X[va], Y[va])
            members[name] = (cal.predict_proba(X[va]), cal.predict_proba(X[te]))
            evaluate(name, *members[name])
        try:
            cols = [FEATURES.index("ret1"), FEATURES.index("volatility"), FEATURES.index("atr_pct")]
            sc = StandardScaler().fit(X[tr][:, cols])
            ph = _hmm_probs(sc.transform(X[tr][:, cols]), Y[tr], sc.transform(X[:, cols]))
            evaluate("hidden_markov_model", ph[va], ph[te])
        except Exception as e:  # HMM fitting can fail to converge on some series
            res["models"]["hidden_markov_model"] = {"error": repr(e)[:200], "passes": False}
    keys = ["logistic_regression", "xgboost", "lightgbm", "catboost"]
    pv = np.mean([members[k][0] for k in keys], axis=0)
    pt = np.mean([members[k][1] for k in keys], axis=0)
    # uncertainty: disagreement of the members on (p_up - p_down); trade only below the validation median
    dis_v = np.std([members[k][0][:, 2] - members[k][0][:, 0] for k in keys], axis=0)
    dis_t = np.std([members[k][1][:, 2] - members[k][1][:, 0] for k in keys], axis=0)
    gate = np.median(dis_v)
    evaluate("ensemble", pv, pt, {"mean_disagreement_test": float(dis_t.mean())})
    pv2, pt2 = pv.copy(), pt.copy()
    pv2[dis_v > gate] = prior
    pt2[dis_t > gate] = prior
    evaluate("ensemble_low_uncertainty", pv2, pt2, {"disagreement_gate": float(gate)})
    res["duration_s"] = time.time() - t0
    res["any_passes"] = any(v.get("passes") for k, v in res["models"].items())
    return res


def run_all(root: str, symbols: list[str], tfs: list[str]) -> dict:
    out = []
    for tf in tfs:
        for s in symbols:
            df = load(root, s, tf)
            if len(df) < 5000:
                continue
            try:
                out.append(study_market(df, s, tf))
            except Exception as e:
                log.exception("ml study failed")
                out.append({"symbol": s, "tf": tf, "error": repr(e)[:300]})
            log.info("ml study %s %s done", s, tf)
    return {"markets": out, "finished": pd.Timestamp.utcnow().isoformat(),
            "any_model_passes": any(m.get("any_passes") for m in out)}


if __name__ == "__main__":
    import json
    import sys
    r = run_all("./data", sys.argv[1].split(","), sys.argv[2].split(","))
    print(json.dumps(r, indent=1, default=float))
