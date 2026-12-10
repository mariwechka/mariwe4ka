import json

import numpy as np
import pandas as pd
import pytest

from research.direction10m import DURATION, MINUTE, Rules, fit, pick, prepare, probabilities, step
from tests.conftest import synthetic


def test_payout_gate_accounts_for_ties():
    rules = Rules()
    assert rules.break_even == pytest.approx(1 / 1.8)
    assert pick(np.array([0.35, 0.10, 0.55]), rules)[0] == 0
    assert pick(np.array([0.60, 0.10, 0.30]), rules)[0] == -1


def test_labels_require_closed_contiguous_minutes_and_fit_on_history():
    candles = synthetic(2500, tf_min=1).reset_index(drop=True)
    finish = int(candles["ts"].iat[-1]) + 30_000
    missing = int(candles["ts"].iat[1200])
    bars, features = prepare(candles.drop(index=1200), finish)
    assert candles["ts"].iat[-1] not in bars.index
    assert pd.isna(features.at[missing - MINUTE, "label"])
    known = missing - 11 * MINUTE
    assert features.at[known, "label"] == np.sign(bars.at[known + DURATION, "close"] - bars.at[known, "close"])
    model, report = fit(features, Rules())
    assert "validation" in report and "holdout" in report
    forecast = probabilities(model, features.dropna().tail(3))
    assert forecast.shape == (3, 3)
    np.testing.assert_allclose(forecast.sum(axis=1), 1)


def test_paper_entry_expiry_and_restart_state():
    rules = Rules()
    t = 1_800_000_000_000
    bars = pd.DataFrame({"close": [100.0]}, index=[t])
    fresh = pd.DataFrame({"feature": [1.0], "label": [np.nan]}, index=[t])
    model = {"columns": ["feature"], "mean": [0], "scale": [1], "coef": [[3]],
             "intercept": [0], "classes": [-1, 1]}
    state = {"pending": None, "balance": 10, "model": model, "report": {"approved": False}, "last_close_ms": 0}
    assert step(state, bars, fresh, rules, t + MINUTE)[0]["action"] == "skip"
    state["report"]["approved"], state["last_close_ms"] = True, 0
    assert step(state, bars, fresh, rules, t + MINUTE + 30_000) == []
    opened = step(state, bars, fresh, rules, t + MINUTE)[0]
    assert opened["action"] == "paper_open" and opened["arrow"] == "up"
    state = json.loads(json.dumps(state))  # checkpoint survives process restart
    intermediate = pd.DataFrame({"close": [110.0]}, index=[t + DURATION - MINUTE])
    assert step(state, intermediate, fresh, rules, t + DURATION)[0]["action"] == "waiting_for_expiry_candle"
    end = pd.DataFrame({"close": [99.0]}, index=[t + DURATION])
    result = step(state, end, fresh, rules, t + DURATION + MINUTE)[0]
    assert result["action"] == "settled" and result["win"] is False
    assert state["balance"] == 9.75
    assert step(state, end, fresh, rules, t + DURATION + MINUTE) == []


def test_missing_expiry_voids_forecast_without_using_later_price():
    rules = Rules()
    t = 1_800_000_000_000
    state = {"pending": {"entry": 100.0, "direction": -1, "expiry_ms": t + MINUTE},
             "balance": 10, "last_close_ms": t + 3 * MINUTE}
    later = pd.DataFrame({"close": [80.0]}, index=[t + 2 * MINUTE])
    events = step(state, later, pd.DataFrame(), rules, t + 3 * MINUTE)
    assert events[0]["action"] == "void"
    assert state["pending"] is None and state["balance"] == 10
