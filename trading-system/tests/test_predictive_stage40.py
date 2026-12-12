import json
import sqlite3

import pytest

from research.predictive import growth40, micro_models
from research.predictive.instruments40 import window_share
from research.predictive.micro import DDL
from research.predictive.void40 import EXEC_RECAL, execution_probability


def test_execution_probability_rises_with_trade_rate_and_is_never_invented():
    assert execution_probability(None) is None
    low, high = execution_probability(.2), execution_probability(5)
    assert 0 < low < high < 1
    assert execution_probability(.2, *EXEC_RECAL) < execution_probability(5, *EXEC_RECAL)


def test_window_share_counts_only_trades_inside_the_entry_window():
    assert window_share([0, 10_000]) == 0.0  # one gap of 10 s: no 1.7 s window contains a trade
    dense = list(range(0, 20_000, 500))
    assert window_share(dense) == 1.0


def test_micro_readiness_gate_and_minute_features(tmp_path):
    path = tmp_path / "micro.sqlite3"
    with sqlite3.connect(path) as db:
        db.executescript(DDL)
        rows = [("BTC-USDT", s, 100., 100.02, 1., 2., 100.01, 2., .1, .2, 50., 60., 3, 1., .5, 2, 100.01, 10, 20)
                for s in range(600, 780)]
        db.executemany("INSERT INTO seconds VALUES(" + ",".join("?" * 19) + ")", rows)
    state = micro_models.readiness(path, 800)
    assert not state["ready"] and state["symbols"]["BTC-USDT"]["rows"] == 180
    feats = micro_models.minute_features(path, "BTC-USDT")
    assert list(feats.index) == [600, 660, 720] and feats.trade_imbalance.iloc[0] == pytest.approx(1 / 3)
    with pytest.raises(micro_models.NotReady):
        micro_models.train(path, 800)


def test_growth40_resumes_from_its_checkpoint(tmp_path, monkeypatch):
    out = tmp_path / "g.jsonl"
    keys = [k for k, _ in growth40.jobs()]
    assert len(keys) == len(set(keys)) == 76
    out.write_text("\n".join(json.dumps({"key": k}) for k in keys[:-1]) + "\n")
    calls = []
    monkeypatch.setattr(growth40, "simulate", lambda **kw: calls.append(kw) or {"ok": 1})
    growth40.main(str(out))
    assert len(calls) == 1 and calls[0]["horizon_h"] == 48


def test_forward_filter_flags_use_fixed_thresholds_and_never_guess():
    from research.predictive.forward40 import forward_skips
    assert forward_skips({"atr_rel": .0005, "volume_ratio": 0.}, 10) == {"H5_abnormal_volatility": False, "H6_liquidity_drop": False}
    assert forward_skips({"atr_rel": .01, "volume_ratio": -3.}, 10) == {"H5_abnormal_volatility": True, "H6_liquidity_drop": True}
    assert forward_skips({"atr_rel": float("nan")}, 15) == {"H5_abnormal_volatility": None}
    assert forward_skips({"atr_rel": .0005}, 6) == {}
