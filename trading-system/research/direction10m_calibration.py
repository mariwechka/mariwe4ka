"""Offline check of claimed confidence on a chronological 10-minute holdout."""
from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np
import pandas as pd
from scipy.optimize import minimize_scalar
from scipy.special import softmax

from research.direction10m_model import DURATION, _prior, _score, _signals_from_probabilities, _train, probabilities
from research.small_capital import wilson
from research.stats import bootstrap_mean

if TYPE_CHECKING:
    from research.direction10m import Rules

EPSILON = 1e-15
CONFIDENCE_BINS = (0, 0.50, 0.55, 0.60, 0.65, 0.70, 0.75, 1)


def scale(probability: np.ndarray, temperature: float) -> np.ndarray:
    if not np.isfinite(temperature) or temperature <= 0:
        raise ValueError("temperature must be finite and positive")
    logits = np.full_like(probability, -np.inf, dtype=float)
    with np.errstate(divide="ignore"):
        np.log(probability, out=logits, where=probability > 0)
    return softmax(logits / temperature, axis=1)


def _loss(probability: np.ndarray, classes: np.ndarray) -> np.ndarray:
    return -np.log(np.clip(probability[np.arange(len(classes)), classes], EPSILON, 1))


def fit_temperature(probability: np.ndarray, classes: np.ndarray) -> float:
    # Fit one parameter on validation predictions. The unseen period is never passed here.
    result = minimize_scalar(
        lambda log_temperature: float(_loss(scale(probability, np.exp(log_temperature)), classes).mean()),
        bounds=(np.log(0.125), np.log(32)), method="bounded",
    )
    if not result.success:
        raise RuntimeError("temperature optimization failed")
    if result.fun >= _loss(probability, classes).mean() - 1e-9:
        return 1.0
    return float(np.exp(result.x))


def reliability(probability: np.ndarray, classes: np.ndarray) -> list[dict]:
    # Probability of a profitable arrow. The tie class is a loss under the current rules.
    arrows = np.where(probability[:, 2] > probability[:, 0], 2, 0)
    confidence = probability[np.arange(len(arrows)), arrows]
    hits = arrows == classes
    buckets = []
    for lower, upper in zip(CONFIDENCE_BINS[:-1], CONFIDENCE_BINS[1:]):
        within = (confidence >= lower) & ((confidence < upper) if upper < 1 else (confidence <= upper))
        count = int(within.sum())
        wins = int(hits[within].sum())
        buckets.append({
            "from": lower, "to": upper, "count": count, "wins": wins,
            "average_confidence": float(confidence[within].mean()) if count else None,
            "realized": wins / count if count else None,
            "wilson_95": wilson(wins, count) if count else None,
        })
    return buckets


def _describe(frame: pd.DataFrame) -> dict:
    return {"rows": len(frame), "first_ms": int(frame.index[0]), "last_ms": int(frame.index[-1])}


def calibration_study(features: pd.DataFrame, rules: Rules) -> dict:
    frame = features.dropna().sort_index()
    if len(frame) < 1000:
        return {"rows": len(frame), "reason": "insufficient labelled history"}
    a, b = int(len(frame) * 0.6), int(len(frame) * 0.8)
    train = _prior(frame.iloc[:a], frame.index[a])
    calibration = _prior(frame.iloc[a:b], frame.index[b])
    holdout = frame.iloc[b:]
    if train["label"].nunique() < 2:
        return {"rows": len(frame), "reason": "training needs at least two outcomes"}
    model = _train(train, "lightgbm")
    temperature = fit_temperature(probabilities(model, calibration), calibration["label"].to_numpy(dtype=int) + 1)
    raw = probabilities(model, holdout)
    calibrated = scale(raw, temperature)
    classes = holdout["label"].to_numpy(dtype=int) + 1
    grid = holdout.index % DURATION == 0  # one forecast per non-overlapping 10-minute outcome window
    targets = np.eye(3)[classes]

    def summarize(forecasts: np.ndarray) -> dict:
        combined = _score(_signals_from_probabilities(holdout, forecasts, rules), rules)
        return {
            "grid_reliability": reliability(forecasts[grid], classes[grid]),
            "log_loss": float(_loss(forecasts, classes).mean()),
            "brier": float(np.square(forecasts - targets).sum(axis=1).mean()),
            "selected": combined,
        }

    delta = _loss(raw, classes)[grid] - _loss(calibrated, classes)[grid]
    return {
        "train": _describe(train), "calibration": _describe(calibration), "holdout": _describe(holdout),
        "grid_rows": int(grid.sum()), "temperature": temperature,
        "before": summarize(raw), "after": summarize(calibrated),
        "paired_log_loss_improvement": bootstrap_mean(delta, n=2000, block=12) if len(delta) >= 5 else None,
    }
