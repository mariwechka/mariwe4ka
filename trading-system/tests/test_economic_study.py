import numpy as np
import pandas as pd
import pytest

from research.adaptive_execution import eligible
from research.economic_costs import book_economics, break_even_bps, threshold
from research.economic_data import HOUR, TEST_START
from research.economic_execution import simulate
from research.economic_study import conditions, panel
from research.market import Instrument
from research.virtual import now_ms
from risk_management.engine import RiskLimits


def test_round_trip_budget_keeps_spread_and_reserve_distinct():
    limits = RiskLimits()
    audit = threshold(limits)
    assert audit["total_bps"] == pytest.approx(10 + 10 + 6 + 20 + 20)
    assert audit["base_replay_bps"] == pytest.approx(10 + 10 + 6 + 5 + 5)
    assert audit["exact_break_even_bps"] > audit["total_bps"]
    assert eligible({"expected": .006599, "entropy": 0, "regime": "range"}, limits)
    assert eligible({"expected": .006601, "entropy": 0, "regime": "range"}, limits) is None
    now = now_ms()
    ins = Instrument("ADA/USDT", "spot", "ADA-USDT", .001, .001, 1, .01, True, False)
    snapshot = book_economics({"ts": now, "recv_ms": now,
                               "asks": [[100.03, .01], [100.08, 1]], "bids": [[99.97, 1]]}, ins, limits)
    assert snapshot["depth_only_bps"] > 0
    assert snapshot["conservative_break_even_bps"] == pytest.approx(
        break_even_bps(100.03, 99.97, .001, .001, 20, 20),
    )
    assert snapshot["maker_fill_probability"] is None


def test_horizon_label_only_uses_next_hour_and_strictly_prior_signals():
    times = np.arange(660) * HOUR + TEST_START
    price = np.linspace(1, 2, len(times))
    candles = pd.DataFrame({"open": price, "close": price + .001, "high": price + .01, "low": price - .01,
                             "volume": 100, "quote_volume": 100}, index=times)
    features = conditions(candles, candles)
    observed = features.index[10]
    changed = candles.copy()
    changed.loc[observed + HOUR:, ["open", "close", "high", "low"]] *= 2
    pd.testing.assert_series_equal(features.loc[observed], conditions(changed, candles).loc[observed])
    for h in (1, 4, 12, 24, 48, 72, 168):
        rows = panel(["X"], {"X": candles}, {"X": features}, h, TEST_START, int(times[-1]) + HOUR)
        assert not rows.empty
        for row in rows.itertuples():
            assert row.entry_ms == row.decision_ms + HOUR
            assert row.due_ms == row.entry_ms + h * HOUR
            expected = (candles.close.loc[row.due_ms - HOUR] / candles.open.loc[row.entry_ms] - 1) * 10_000
            assert row.gross_bps == pytest.approx(expected)


def test_hourly_risk_gap_and_fee_reconciliation():
    symbol = "ADA/USDT"
    ins = Instrument(symbol, "spot", "ADA-USDT", .001, .001, 1, .01, True, False)
    start = TEST_START + 2 * HOUR
    candle = pd.DataFrame({"open": [100, 97], "high": [100.2, 98], "low": [99.8, 95], "close": [100.1, 97]},
                          index=[start, start + HOUR])
    idea = {"symbol": symbol, "decision_ms": start - HOUR, "entry_ms": start, "due_ms": start + 2 * HOUR,
            "rank": .2, "atr": .005, "turnover": 10_000_000, "range_24h": .02}
    result, daily = simulate([idea], {symbol: candle}, {symbol: ins}, TEST_START, TEST_START + 24 * HOUR, 5)
    assert result["closed"] == 1
    assert result["exits"] == {"gap or risk breaker": 1}
    assert result["gross"] == pytest.approx(-.072)
    assert result["net"] == pytest.approx(result["gross"] - result["fees"] - result["spread_and_slippage"])
    assert daily.sum() == pytest.approx(result["net"] / 10)
