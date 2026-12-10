"""Chronological model selection and payout-aware evaluation for 10-minute arrows."""
from __future__ import annotations

from functools import lru_cache
from typing import TYPE_CHECKING

import numpy as np
import pandas as pd
from lightgbm import Booster, LGBMClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler

from research.small_capital import wilson
from research.stats import bootstrap_mean

if TYPE_CHECKING:
    from research.direction10m import Rules

MINUTE = 60_000
HORIZON = 10
DURATION = HORIZON * MINUTE
MIN_EVALUATED = 100
PROBABILITY_BUFFER = 0.025
MODELS = ("logistic", "lightgbm")


def _train(frame: pd.DataFrame, kind: str) -> dict:
    x, y = frame.drop(columns="label"), frame["label"].astype(int)
    if kind == "lightgbm":
        fitted = LGBMClassifier(n_estimators=120, learning_rate=0.04, num_leaves=7, max_depth=3,
                                min_child_samples=100, reg_lambda=4, n_jobs=1, random_state=0,
                                deterministic=True, force_col_wise=True, verbosity=-1).fit(x, y)
        return {"kind": kind, "columns": list(x), "classes": fitted.classes_.tolist(),
                "booster": fitted.booster_.model_to_string()}
    scaler = StandardScaler().fit(x)
    fitted = LogisticRegression(max_iter=500, alpha=10).fit(scaler.transform(x), y)
    return {"kind": kind, "columns": list(x), "classes": fitted.classes_.tolist(),
            "mean": scaler.mean_.tolist(), "scale": scaler.scale_.tolist(),
            "coef": fitted.coef_.tolist(), "intercept": fitted.intercept_.tolist()}


@lru_cache(maxsize=4)
def _booster(serialized: str) -> Booster:
    return Booster(model_str=serialized)


def probabilities(model: dict, features: pd.DataFrame) -> np.ndarray:
    values = features[list(model["columns"])].to_numpy()
    if model.get("kind") == "lightgbm":
        raw = _booster(model["booster"]).predict(values, num_threads=1)
        if raw.ndim == 1:
            raw = np.column_stack((1 - raw, raw))
    else:
        normalized = (values - model["mean"]) / model["scale"]
        logits = normalized @ np.asarray(model["coef"]).T + model["intercept"]
        if logits.shape[1] == 1:
            logits = np.column_stack((np.zeros(len(logits)), logits[:, 0]))
        scores = np.exp(logits - logits.max(axis=1, keepdims=True))
        raw = scores / scores.sum(axis=1, keepdims=True)
    out = np.zeros((len(features), 3))
    out[:, np.asarray(model["classes"]) + 1] = raw
    return out


def pick(row: np.ndarray, rules: Rules) -> tuple[int, float]:
    direction = 1 if row[2] > row[0] else -1
    confidence = float(row[direction + 1])
    return (direction if confidence > rules.break_even + PROBABILITY_BUFFER else 0), confidence


def _signals(frame: pd.DataFrame, model: dict, rules: Rules) -> list[tuple[int, int]]:
    return _signals_from_probabilities(frame, probabilities(model, frame), rules)


def _signals_from_probabilities(frame: pd.DataFrame, forecasts: np.ndarray, rules: Rules) -> list[tuple[int, int]]:
    signals = []
    next_open = 0
    for ts, label, row in zip(frame.index, frame["label"], forecasts, strict=True):
        direction, _ = pick(row, rules)
        if ts >= next_open and direction:
            next_open = ts + DURATION
            signals.append((direction, int(label)))
    return signals


def _score(signals: list[tuple[int, int]], rules: Rules) -> dict:
    count = len(signals)
    hits = np.array([direction == outcome for direction, outcome in signals], dtype=bool)
    wins = int(hits.sum())
    returns = np.where(hits, rules.payout, -1.0)
    net = float(returns.sum())
    lower, _ = wilson(wins, count)
    block_lower = bootstrap_mean(returns, n=2000, block=12)["lo"] if count >= 5 else None
    baseline_hits = {name: sum(outcome == side for _, outcome in signals)
                     for name, side in (("up", 1), ("down", -1))}
    baseline = {name: hits * rules.payout - (count - hits) for name, hits in baseline_hits.items()}
    return {
        "signals": count, "wins": wins, "win_rate": wins / count if count else None,
        "win_rate_lower_bound": lower, "net_units": net, "block_bootstrap_lower": block_lower,
        "baseline_net_units": baseline,
        "passed": (count >= MIN_EVALUATED and lower > rules.break_even and block_lower is not None
                   and block_lower > 0 and wins > max(baseline_hits.values())),
    }


def _prior(frame: pd.DataFrame, boundary_ms: int) -> pd.DataFrame:
    """Purge labels whose outcome timestamp lands in the next period."""
    return frame.loc[frame.index + DURATION < boundary_ms]


def fit_models(features: pd.DataFrame, rules: Rules, *, model_kinds: tuple[str, ...] = MODELS) -> tuple[dict | None, dict]:
    frame = features.dropna().sort_index()
    report = {"symbol": rules.symbol, "horizon_minutes": HORIZON, "bars": len(frame),
              "payout": rules.payout, "stake": rules.stake, "break_even": rules.break_even,
              "signal_probability_floor": rules.break_even + PROBABILITY_BUFFER, "approved": False}
    if len(frame) < 1000:
        return None, report | {"reason": "insufficient labelled history"}
    a, b, c = (int(len(frame) * fraction) for fraction in (0.6, 0.7, 0.8))
    windows = [
        (_prior(frame.iloc[:a], frame.index[a]), _prior(frame.iloc[a:b], frame.index[b])),
        (_prior(frame.iloc[:b], frame.index[b]), _prior(frame.iloc[b:c], frame.index[c])),
    ]
    if any(train["label"].nunique() < 2 for train, _ in windows):
        return None, report | {"reason": "training needs at least two observed outcomes"}
    candidates = {}
    for kind in model_kinds:
        signals_by_fold = [_signals(fold, _train(train, kind), rules) for train, fold in windows]
        folds = [_score(signals, rules) for signals in signals_by_fold]
        result = _score([signal for signals in signals_by_fold for signal in signals], rules)
        result["passed"] &= all(fold["net_units"] > 0 for fold in folds)
        candidates[kind] = result | {"folds": folds}

    def rank(kind: str) -> tuple:
        score = candidates[kind]
        lower = score["block_bootstrap_lower"]
        return score["passed"], lower if lower is not None else -float("inf"), score["net_units"]

    chosen = max(model_kinds, key=rank)
    model = _train(_prior(frame.iloc[:c], frame.index[c]), chosen)
    holdout = _score(_signals(frame.iloc[c:], model, rules), rules)
    return model, report | {"selected_model": chosen, "candidate_validation": candidates,
                            "holdout_start_ms": int(frame.index[c]),
                            "validation": candidates[chosen], "holdout": holdout,
                            "approved": candidates[chosen]["passed"] and holdout["passed"]}
