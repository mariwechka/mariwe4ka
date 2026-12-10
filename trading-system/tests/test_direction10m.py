import json
import sqlite3

import numpy as np
import pandas as pd
import pytest

from research import direction10m
from research.direction10m import DURATION, MINUTE, Rules, fit, pick, prepare, probabilities, step
from research.direction10m_model import _prior, _score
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
    _, prefix = prepare(candles.loc[candles["ts"] <= known], known + MINUTE)
    pd.testing.assert_series_equal(prefix.loc[known].drop("label"), features.loc[known].drop("label"))
    model, report = fit(features, Rules())
    assert "validation" in report and "holdout" in report
    assert set(report["candidate_validation"]) == {"logistic", "lightgbm"}
    assert len(report["validation"]["folds"]) == 2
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
    assert step(state, bars, fresh, rules, t + MINUTE)[0]["action"] == "shadow_open"
    assert step(state, bars, fresh, rules, t + MINUTE - 30_000)[0]["action"] != "paper_open"
    state["report"]["approved"], state["last_close_ms"], state["pending"] = True, 0, None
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


def test_shadow_outcome_keeps_balance_and_drawdown_halts_new_stakes():
    rules = Rules()
    t = 1_800_000_000_000
    bars = pd.DataFrame({"close": [99.0]}, index=[t])
    pending = {"expiry_ms": t + MINUTE, "entry": 100.0, "direction": 1}
    state = {"pending": pending | {"shadow": True}, "balance": 8.25, "report": {"approved": True},
             "peak": 10, "last_close_ms": t + MINUTE, "loss_limit_reached": False}
    result = step(state, bars, pd.DataFrame(), rules, t + MINUTE)[0]
    assert result["action"] == "shadow_settled" and result["net"] == 0
    assert state["balance"] == 8.25 and not state["loss_limit_reached"]
    state["pending"] = pending
    result = step(state, bars, pd.DataFrame(), rules, t + MINUTE)[0]
    assert result["action"] == "settled" and state["balance"] == 8
    assert state["loss_limit_reached"]


def test_purges_overlapping_labels_and_rejects_constant_direction():
    rules = Rules()
    t = 1_800_000_000_000
    index = [t - DURATION - MINUTE, t - DURATION, t - MINUTE]
    assert list(_prior(pd.DataFrame(index=index), t).index) == index[:1]
    constant = _score([(1, 1)] * 180 + [(1, -1)] * 20, rules)
    mixed = _score([(1, 1), (-1, -1)] * 100, rules)
    assert constant["block_bootstrap_lower"] > 0 and not constant["passed"]
    assert mixed["passed"]


async def test_upgrades_saved_paper_state_and_preserves_pending_settlement(tmp_path, monkeypatch):
    t = 1_800_000_000_000
    path = tmp_path / "direction10m.sqlite3"
    initial = {"config": {"version": 1, "rules": {"symbol": "BTC/USDT", "payout": 0.8, "stake": 0.25}},
               "balance": 9, "last_close_ms": t + MINUTE,
               "pending": {"expiry_ms": t + MINUTE, "entry": 1, "direction": 1}}
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE experiment(id INTEGER PRIMARY KEY, state TEXT)")
        db.execute("INSERT INTO experiment VALUES(1, ?)", (json.dumps(initial),))
        db.execute("CREATE TABLE events(id INTEGER PRIMARY KEY, event TEXT)")
        db.execute("INSERT INTO events(event) VALUES (?)", ('{"action":"settled","balance":11.25,"win":true}',))

    class PublicFeed:
        def __init__(self, _root):
            pass

        async def update(self, *_args):
            return pd.DataFrame({"ts": [t], "open": [2], "high": [2], "low": [2], "close": [2], "volume": [1]})

        async def close(self):
            pass

    class StopLoop(Exception):
        pass

    async def stop_after_checkpoint(_seconds):
        raise StopLoop

    monkeypatch.setattr(direction10m, "Downloader", PublicFeed)
    monkeypatch.setattr(direction10m.time, "time_ns", lambda: (t + MINUTE) * 1_000_000)
    monkeypatch.setattr(direction10m.asyncio, "sleep", stop_after_checkpoint)
    with pytest.raises(StopLoop):
        await direction10m.run(Rules(), tmp_path, 21, True)
    saved = direction10m.status(tmp_path)
    assert saved["balance"] == pytest.approx(9.2)
    assert saved["peak"] == pytest.approx(11.25)
    assert saved["pending"] is None and saved["loss_limit_reached"]
    assert saved["events"]["settled"] == {"count": 2, "wins": 2}
