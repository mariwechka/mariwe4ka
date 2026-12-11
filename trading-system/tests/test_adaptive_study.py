import math

import numpy as np
import pandas as pd
import pytest

from research.adaptive_execution import eligible, maker_entry, simulate
from research.adaptive_study import (CAL_START, CONTROL_END, CONTROL_START, DAY_MS, FIT_END, FIT_START, FULL,
                                    MINUTE_MS, features, interval, risk_summary, samples, splits)
from research.market import Instrument
from risk_management.engine import RiskLimits


def test_causal_features_and_exact_future_minutes():
    idx = pd.Index(np.arange(0, 1700 * MINUTE_MS, MINUTE_MS))
    mids = 100 + np.arange(len(idx)) / 60 + np.sin(np.arange(len(idx)))
    market = pd.DataFrame({"open": mids, "close": mids + .001, "high": mids + .2, "low": mids - .2,
                           "volume": 70, "quote_volume": 8000}, index=idx)
    change = market.copy()
    i = 1600
    change.loc[idx[i] + MINUTE_MS:, ["open", "close", "high", "low", "quote_volume"]] *= 2
    before, after = features(market, market), features(change, market)
    pd.testing.assert_series_equal(before.loc[idx[i]], after.loc[idx[i]])
    for h in (1, 5, 15, 30):
        selected = samples(market, before, "BTC/USDT", h)
        decision = selected.iloc[-1]
        raw = int(decision.name // MINUTE_MS)
        assert decision.entry_ms == idx[raw + 2]
        assert decision.due_ms == idx[raw + h + 1] + MINUTE_MS
        assert decision.realized == pytest.approx(market.close.iloc[raw + h + 1] / market.open.iloc[raw + 2] - 1)
        missing = market.copy()
        missing.loc[decision.entry_ms, "low"] = np.nan
        assert decision.name not in samples(missing, before, "BTC/USDT", h).index
    assert all(np.isfinite(before.loc[idx[i], list(FULL)].astype(float)))


def test_time_purge_and_symbol_holdout():
    info = [
        ("BTC/USDT", FIT_START, FIT_START + 60_000),
        ("ETH/USDT", CAL_START - 60_000, CAL_START),  # crosses training boundary
        ("ETH/USDT", CAL_START, CAL_START + 60_000),
        ("BTC/USDT", FIT_END - 60_000, FIT_END),     # crosses calibration boundary
        ("BTC/USDT", CONTROL_START, CONTROL_START + 60_000),
        ("LTC/USDT", CAL_START, CAL_START + 60_000),
        ("LTC/USDT", CONTROL_START, CONTROL_START + 60_000),
        ("LINK/USDT", CONTROL_END - 60_000, CONTROL_END),
    ]
    train, cal, holdout = splits(pd.DataFrame(info, columns=["symbol", "decision_ms", "due_ms"]))
    assert list(train.index) == [0]
    assert list(cal.index) == [2]
    assert list(holdout.index) == [6]


def test_maker_requires_through_and_can_partially_fill():
    ins = Instrument("LTC/USDT", "spot", "LTC-USDT", .001, .001, 1, .01, True, False)
    assert maker_entry(100, 99.97, 500, ins, .02, "maker_through_3bps") is None
    assert maker_entry(100, 99.8, 1, ins, .02, "maker_through_3bps") is None
    fill = maker_entry(100, 99.9, 65, ins, .02, "maker_through_3bps")
    assert fill == pytest.approx((99.97, .006, 99.97 * .006 * .0008))
    assert maker_entry(100, 99.9, 65, ins, .02, "maker_through_8bps") is None


def test_offline_portfolio_costs_circuit_accounting_and_abstention():
    ins = Instrument("LTC/USDT", "spot", "LTC-USDT", .001, .001, 1, .01, True, False)
    t = CONTROL_START + 60_000
    bars = pd.DataFrame({"open": [100., 100.5], "low": [99.9, 100.4], "close": [100.4, 101.],
                         "volume": [10000., 10000.]}, index=[t, t + 60_000])
    row = {"decision_ms": t - 60_000, "entry_ms": t, "due_ms": t + 120_000, "expected": .02,
           "entropy": .6, "turnover": 30_000_000, "range_24h": .03, "atr": .003, "regime": "range", "symbol": ins.symbol}
    outcome, trades = simulate([row, row], {ins.symbol: bars}, {ins.symbol: ins})
    assert outcome["closed"] == 1
    last = trades[0]
    assert math.isclose(outcome["balance"], 10 + last["gross"] - last["fee"] - last["execution_cost"])
    assert eligible({**row, "expected": .003}, RiskLimits()) == "expected return below conservative costs"
    assert "downward regime" in eligible({**row, "regime": "trend_down"}, RiskLimits())
    assert risk_summary(trades, CONTROL_START, CONTROL_START + 13 * DAY_MS)["p_target_100"] is None
    assert risk_summary(trades, CONTROL_START, CONTROL_START + 13 * DAY_MS)["p_loss_ge_15pct"] is None
    assert interval(np.zeros(13))["p"] == 1
