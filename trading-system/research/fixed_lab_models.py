"""Separate research fit with completed UTC-day calibration and holdout windows."""
from contextlib import closing
import hashlib
import json
import math

import numpy as np
from sklearn.ensemble import GradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler
from sklearn.pipeline import make_pipeline

from research.fixed_time import SYMBOLS, open_db
from research.fixed_lab_signals import HORIZONS_MIN

DAY_MS = 86_400_000
VERSION = "lab-closed-days-v1"
CLASSES = ("DOWN", "FLAT", "UP")
FACTORS = ("ema", "momentum", "reversion", "book", "flow", "reversal", "breakout", "volume", "peer")


def vector(snapshot):
    return [snapshot["signals"].get(key, 0) for key in FACTORS]


def embargoed(rows, cut, horizon):
    groups = ([], [], [])
    last = 0
    for row in rows:
        issued, end = row["issued_ms"], row["exit_ms"]
        if issued < last:
            continue
        boundary = cut - 2 * DAY_MS if issued < cut - 2 * DAY_MS else cut - DAY_MS if issued < cut - DAY_MS else cut
        if end + horizon * 60_000 >= boundary:
            continue
        index = 0 if boundary == cut - 2 * DAY_MS else 1 if boundary == cut - DAY_MS else 2
        groups[index].append(row)
        last = end
    return groups


def _evidence(factory, data):
    (x, y), (cal, truth), (test, outcome) = data
    learner = factory()
    learner.fit(x, y)
    order = [CLASSES.index(key) for key in learner.classes_]
    labels = {key: (sum(truth == key) + 1) / (len(truth) + 3) for key in CLASSES}
    onehot = np.array([[int(label == key) for key in CLASSES] for label in outcome])

    def padded(raw):
        result = np.full((len(raw), len(CLASSES)), 1e-7)
        result[:, order] = raw
        return result / result.sum(axis=1, keepdims=True)

    def temperature(raw, t):
        p = np.maximum(raw, 1e-8) ** (1 / t)
        return p / p.sum(axis=1, keepdims=True)

    cal_raw = padded(learner.predict_proba(cal))
    cal_idx = [CLASSES.index(t) for t in truth]
    temp = min((.8, 1., 1.25, 1.6, 2., 3.),
               key=lambda t: -np.log(temperature(cal_raw, t)[np.arange(len(cal)), cal_idx]).mean())
    final = temperature(padded(learner.predict_proba(test)), temp)
    brier = float(((final - onehot) ** 2).sum(axis=1).mean())
    baseline = float(((onehot - list(labels.values())) ** 2).sum(axis=1).mean())
    accuracy = float((np.asarray(CLASSES)[final.argmax(axis=1)] == outcome).mean())

    def predict(snapshot):
        raw = padded(learner.predict_proba([vector(snapshot)]))
        return dict(zip(CLASSES, temperature(raw, temp)[0].tolist()))

    # Prefix walk-forward check stays inside the fitting window.
    pivot = int(len(y) * .65)
    walk = None
    if len(set(y[:pivot - 1])) >= 2:
        prefix = factory().fit(x[:pivot - 1], y[:pivot - 1])
        walk = float((prefix.predict(x[pivot:]) == y[pivot:]).mean())
    coefficients = None
    if hasattr(learner, "named_steps"):
        classifier = learner.named_steps["logisticregression"]
        standard = learner.named_steps["standardscaler"]
        coefficients = {"weights": classifier.coef_.tolist(), "intercept": classifier.intercept_.tolist(),
                        "mean": standard.mean_.tolist(), "scale": standard.scale_.tolist()}
    return predict, {"temperature": temp, "brier": brier, "baseline_brier": baseline,
                     "accuracy": accuracy, "walk_forward_train_accuracy": walk, "coefficients": coefficients}


def fit_day(root, cut):
    active = {}
    audit = {}
    with closing(open_db(root, readonly=True)) as db:
        for symbol in SYMBOLS:
            for h in HORIZONS_MIN:
                key = f"{symbol}.{h}"
                rows = db.execute("""SELECT f.issued_ms,f.exit_ms,f.outcome,s.data FROM lab_forecasts f
                    JOIN lab_scans s USING(symbol,issued_ms)
                    WHERE f.symbol=? AND f.minutes=? AND f.issued_ms>=? AND f.issued_ms<?
                    AND f.outcome IN ('UP','DOWN','FLAT')
                    GROUP BY f.issued_ms / ? HAVING f.issued_ms=min(f.issued_ms)
                    ORDER BY f.issued_ms""", (symbol, h, cut - 9 * DAY_MS, cut, h * 60_000)).fetchall()
                groups = embargoed(rows, cut, h)
                counts = [len(x) for x in groups]
                audit[key] = {"fit": counts[0], "calibration": counts[1], "holdout": counts[2],
                              "through_ms": cut, "state": "insufficient", "features": FACTORS}
                if any(n < need for n, need in zip(counts, (120, 40, 40))):
                    continue
                data = [(np.asarray([vector(json.loads(r["data"])) for r in g]), np.asarray([r["outcome"] for r in g])) for g in groups]
                if len(set(data[0][1])) < 2:
                    continue
                metrics = {}
                for name, factory in (
                    ("logistic", lambda: make_pipeline(StandardScaler(), LogisticRegression(max_iter=350, random_state=34))),
                    ("gradient", lambda: GradientBoostingClassifier(max_depth=2, n_estimators=45, random_state=34)),
                ):
                    predict, scores = _evidence(factory, data)
                    version = hashlib.sha256(f"{VERSION}:{key}:{name}:{cut}:{counts}".encode()).hexdigest()[:16]
                    metrics[name] = {"version": version, **scores, "fit_ms": groups[0][0]["issued_ms"],
                                     "holdout_ms": [cut - DAY_MS, cut]}
                    if scores["brier"] < scores["baseline_brier"]:
                        active[symbol, h, name] = {"version": version, "probabilities": predict}
                audit[key].update(state="reviewed", models=metrics)
                # A fixed reference family may inform ranking. Holdout winners are never selected dynamically.
                if (reference := active.get((symbol, h, "logistic"))) is not None:
                    active[symbol, h, "reference"] = reference
    return active, audit
