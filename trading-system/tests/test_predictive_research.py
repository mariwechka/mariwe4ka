import json

import numpy as np
import pandas as pd

from research.predictive import research as R
from research.predictive.features import HORIZONS, MINUTE
from tests.test_predictive_features import bars


def test_simulate_one_open_contract_and_ev_threshold():
    T, S, H = 30, 3, len(HORIZONS)
    p = np.full((T, S, H), .5)
    p[0, 1, 2] = .9          # strong UP on symbol 1, horizon 3 minutes at t=0
    p[1, 0, 0] = .95         # must be ignored: the account is busy until t=3
    p[3, 2, 0] = .1          # strong DOWN at t=3
    y = np.zeros((T, S, H))
    y[0, 1, 2] = 1
    flat = np.zeros((T, S, H), bool)
    trades = R.simulate(np.arange(T) * MINUTE, p, y, flat, np.zeros((1, S, H)), list(range(H)))
    assert [(t[0] // MINUTE, t[1], t[2], t[4], t[5]) for t in trades] == [(0, 1, 3, .85, True), (3, 2, 1, .85, False)]


def test_flat_returns_stake_and_missing_label_is_void():
    up = np.array([True, True, False])
    res = R.outcome(up, np.array([1., np.nan, np.nan]), np.array([False, True, False]))
    assert res[0] == R.PAYOUT and res[1] == 0 and np.isnan(res[2])
    stats = R.trade_stats([(0, 0, 1, .1, .85, True), (MINUTE, 0, 1, .1, -1., True), (2 * MINUTE, 0, 1, .1, np.nan, True)])
    assert stats["trades"] == 2 and stats["voids"] == 1 and stats["profit_factor"] == .85


def test_pipeline_end_to_end_on_synthetic_data(tmp_path, monkeypatch):
    days = 13
    n = days * 1440
    data = tmp_path / "data"
    data.mkdir()
    for i, s in enumerate(R.SYMBOLS):
        okx, binance = bars(n, seed=i)
        okx.to_parquet(data / f"okx-{s}.parquet")
        binance.to_parquet(data / f"binance-{s}.parquet")
    wf = dict(R.WF, train_days=4, calibration_days=1, test_days=1, step_days=1, folds=2)
    monkeypatch.setattr(R, "WF", wf)
    monkeypatch.setattr(R, "P", dict(R.P, data=dict(R.P["data"], development_days=9, holdout_days=2)))
    monkeypatch.setattr(R, "MODELS", ("logistic", "lightgbm"))
    monkeypatch.setattr(R, "ENSEMBLE_OF", ("logistic", "lightgbm"))
    monkeypatch.setenv("WORKERS", "1")
    result = R.main(data, tmp_path / "out")
    assert result["protocol"] == R.digest()
    assert "lightgbm|adaptive" in result["development"]["policies"]
    assert "lightgbm|5" in result["holdout"]["metrics"]
    # random-walk data must not produce a promoted model
    assert not any(p["promoted"] for p in result["promotion"])
    saved = json.loads((tmp_path / "out" / "research.json").read_text())
    assert saved["dev_end"] - saved["start"] == 9 * 1440 * MINUTE
    assert pd.read_parquet(tmp_path / "out" / "trades.parquet").shape[1] == 9
    from research.predictive.summarize import main as summarize
    s = summarize(tmp_path / "out", paths=50)
    assert s["paper"]["opened"] is False and s["verdict"].startswith("No model passed")
    assert [h["h"] for h in s["horizons"]] == list(R.HORIZONS)
