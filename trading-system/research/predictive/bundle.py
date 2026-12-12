"""Model bundles as plain JSON (LightGBM text model or logistic coefficients): no pickle is ever loaded."""
import json
import time
from pathlib import Path

import numpy as np

from research.predictive.features import HORIZONS, MINUTE
from research.predictive.protocol import VERSION, digest

DAY = 1440 * MINUTE
SUPPORTED = ("logistic", "lightgbm", "random_forest")


def export(panel, model_name, out_path, status="shadow", evidence=None, horizons_only=None):
    """Fit on the latest 60 days (every 5th minute), calibrate on the 10 days after them, as in the protocol."""
    from research.predictive import research as R
    if model_name not in SUPPORTED:
        raise ValueError(f"bundle supports {SUPPORTED}")
    end = int(panel.ts.max()) // DAY * DAY
    cal = (end - R.WF["calibration_days"] * DAY, end)
    train = (cal[0] - R.WF["train_days"] * DAY, cal[0])
    tr, ca = R.rows(panel, train, R.WF["train_every_nth_minute"]), R.rows(panel, cal)
    horizons = {}
    for h in horizons_only or HORIZONS:
        _, model, ab, cols = R.fit_predict(model_name, panel, tr, ca, ca[:1], h)
        trf = panel.loc[tr]
        pflat = {}
        for s in R.SYMBOLS:
            sel = trf[trf.symbol == s]
            avail = sel[f"y{h}"].notna() | sel[f"flat{h}"]
            pflat[s] = float(sel.loc[avail, f"flat{h}"].mean())
        if model_name == "lightgbm":
            spec = {"lightgbm": model.booster_.model_to_string()}
        elif model_name == "random_forest":
            spec = forest_spec(model)
        else:
            scaler, lr = model[0], model[1]
            spec = {"mean": scaler.mean_.tolist(), "scale": scaler.scale_.tolist(),
                    "coef": lr.coef_[0].tolist(), "intercept": float(lr.intercept_[0])}
        horizons[str(h)] = dict(spec, platt=list(ab), pflat=pflat)
    bundle = {"version": f"{VERSION}-{model_name}-{time.strftime('%Y%m%d', time.gmtime(end / 1000))}",
              "protocol": digest(), "model": model_name, "status": status, "features": cols,
              "train": train, "calibration": cal, "created_ms": int(time.time() * 1000),
              "evidence": evidence or {}, "horizons": horizons}
    Path(out_path).write_text(json.dumps(bundle), encoding="utf-8")
    return bundle


def forest_spec(model):
    return {"forest": [{"left": t.tree_.children_left.tolist(), "right": t.tree_.children_right.tolist(),
                        "feature": t.tree_.feature.tolist(), "threshold": t.tree_.threshold.tolist(),
                        "p": (t.tree_.value[:, 0, 1] / t.tree_.value[:, 0].sum(axis=1)).tolist()}
                       for t in model.estimators_]}


def _leaf(tree, x):
    node = 0
    while tree["left"][node] != -1:
        node = tree["left"][node] if x[tree["feature"][node]] <= tree["threshold"][node] else tree["right"][node]
    return tree["p"][node]


class Predictor:
    def __init__(self, bundle):
        self.bundle = bundle
        self.features = bundle["features"]
        self.models = {}
        for h, spec in bundle["horizons"].items():
            if "forest" in spec:
                self.models[int(h)] = ("forest", None, spec)
            elif "lightgbm" in spec:
                import lightgbm
                self.models[int(h)] = ("lightgbm", lightgbm.Booster(model_str=spec["lightgbm"]), spec)
            else:
                self.models[int(h)] = ("logistic", None, spec)

    @classmethod
    def load(cls, path):
        return cls(json.loads(Path(path).read_text(encoding="utf-8")))

    def predict(self, row, symbol):
        """Calibrated P(UP) and P(FLAT) per horizon for one feature row; None where inputs are missing."""
        x = np.array([row.get(f, np.nan) for f in self.features], dtype=np.float64)
        if not np.isfinite(x).all():
            return {h: None for h in self.models}
        out = {}
        for h, (kind, booster, spec) in self.models.items():
            if kind == "lightgbm":
                raw = float(booster.predict(x.reshape(1, -1))[0])
            elif kind == "forest":
                x32 = x.astype(np.float32).astype(np.float64)  # sklearn compares float32 inputs with the thresholds
                raw = float(np.mean([_leaf(tree, x32) for tree in spec["forest"]]))
            else:
                z = (x - spec["mean"]) / np.where(np.array(spec["scale"]) == 0, 1, spec["scale"])
                raw = 1 / (1 + np.exp(-(z @ np.array(spec["coef"]) + spec["intercept"])))
            raw = min(max(raw, 1e-6), 1 - 1e-6)
            a, b = spec["platt"]
            p = 1 / (1 + np.exp(-(a * np.log(raw / (1 - raw)) + b)))
            out[h] = {"p_up": float(p), "p_flat": float(spec["pflat"].get(symbol, 0.))}
        return out
