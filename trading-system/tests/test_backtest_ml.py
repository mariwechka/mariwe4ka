import numpy as np
import pandas as pd
import pytest

from backtesting import metrics as M
from backtesting.engine import BacktestConfig, Backtester, RandomStrategy, buy_and_hold, run_with_baselines, stress, walk_forward
from machine_learning.model import FEATURES, Predictor, chrono_split, ece, make_features, make_labels, train


@pytest.fixture(scope="module")
def bt(btc15):
    return Backtester(BacktestConfig()).run(btc15)


def test_backtest_runs_on_real_data_and_reports_everything(bt):
    m = bt["metrics"]
    for k in ("total_return", "net_profit", "win_rate", "profit_factor", "sharpe", "sortino", "max_drawdown", "expectancy",
              "avg_win", "avg_loss", "trades", "max_consecutive_wins", "max_consecutive_losses", "fees_paid", "warnings"):
        assert k in m
    assert m["final_equity"] == pytest.approx(m["initial_balance"] + m["net_profit"])
    assert sum(t["pnl"] for t in bt["trades"]) == pytest.approx(m["net_profit"], abs=0.01)
    for t in bt["trades"]:
        assert t["fees"] > 0 and t["entry_time"] <= t["exit_time"]   # same-bar stop-outs are possible


def test_backtest_has_no_lookahead(btc15, bt):
    """Trades closed before the cut are identical when the future is removed."""
    cut = 2000
    part = Backtester(BacktestConfig()).run(btc15.iloc[:cut])
    cut_time = str(btc15.index[cut - 3])
    full_before = [t for t in bt["trades"] if t["exit_time"] < cut_time]
    part_before = [t for t in part["trades"] if t["exit_time"] < cut_time]
    assert full_before == part_before


def test_costs_matter(btc15):
    cheap = Backtester(BacktestConfig(fee=0.0, slippage_bps=0, spread_bps=0, vol_slippage=0)).run(btc15)
    dear = Backtester(BacktestConfig(fee=0.003, slippage_bps=10)).run(btc15)
    if cheap["metrics"]["trades"] and dear["metrics"]["trades"]:
        assert dear["metrics"]["expectancy"] < cheap["metrics"]["expectancy"]


def test_partial_fills_limited_by_volume(btc15):
    r = Backtester(BacktestConfig(participation=1e-6, risk={"max_position_pct": 1.0, "max_total_exposure": 1.0})).run(btc15)
    assert all(t["partial_entry"] for t in r["trades"])


def test_baselines_and_stress_and_walk_forward(btc15):
    small = btc15.iloc[-1500:]
    r = run_with_baselines(small, BacktestConfig())
    assert set(r["baselines"]) == {"buy_and_hold", "random_entries", "trend_only"}
    s = stress(small, BacktestConfig())
    assert set(s) == {"base", "fees_x2", "slippage_x3", "latency_3_bars", "low_liquidity", "crash_15pct_gap"}
    wf = walk_forward(btc15.iloc[-2400:], BacktestConfig(), folds=2, grid=(0.3,))
    assert wf["n_folds"] == 2 and all("oos" in f for f in wf["folds"])


def test_metrics_math():
    eq = pd.Series([100, 110, 99, 120.0], index=pd.date_range("2026", periods=4, freq="15min", tz="UTC"))
    m = M.compute(eq, [{"pnl": 10}, {"pnl": -11}, {"pnl": 21}], "15m", 100)
    assert m["win_rate"] == pytest.approx(2 / 3, abs=1e-3) and m["profit_factor"] == pytest.approx(31 / 11, abs=1e-3)
    assert m["max_drawdown"] == pytest.approx(0.1) and m["max_consecutive_losses"] == 1


def test_high_win_rate_negative_expectancy_flagged():
    eq = pd.Series(np.linspace(100, 90, 10), index=pd.date_range("2026", periods=10, freq="15min", tz="UTC"))
    m = M.compute(eq, [{"pnl": 1}] * 8 + [{"pnl": -20}] * 2, "15m", 100)
    assert any("negative expectancy" in w for w in m["warnings"])


def test_ml_split_has_embargo():
    tr, va, te = chrono_split(1000, horizon=8)
    assert tr.stop + 8 <= va.start and va.stop + 8 <= te.start


def test_ml_labels_and_features(btc15):
    y = make_labels(btc15, 8)
    assert y.iloc[-8:].isna().all() and y.dropna().isin([0, 1, 2]).all()
    f_full = make_features(btc15)
    f_part = make_features(btc15.iloc[:1500])
    pd.testing.assert_frame_equal(f_full.iloc[:1500].dropna(), f_part.dropna(), check_freq=False)


def test_ml_train_reports_honestly(btc15, tmp_path, btc1h):
    r = train(btc15, 8, str(tmp_path), "m")
    m = r.metrics
    assert {"train", "validation", "test", "passes", "verdict", "overfit_gap"} <= set(m)
    assert m["test"]["n"] > 100 and 0 <= m["test"]["ece"] <= 1
    test = m["test"]
    assert m["passes"] == (test["logloss"] < test["baseline_logloss"] and test["ece"] < 0.1
                           and test["trading"]["trades"] >= 30 and test["trading"]["ci_lo"] > 0)
    from indicators.ta import compute_all
    p = Predictor(r.path).predict(compute_all(btc15))
    assert p["p_up"] + p["p_down"] + p["p_flat"] == pytest.approx(1) and 0 <= p["uncertainty"] <= 1


def test_ece_perfect_calibration():
    probs = np.array([[0.0, 0.0, 1.0]] * 10)
    assert ece(probs, np.array([2] * 10))[0] == pytest.approx(0)
