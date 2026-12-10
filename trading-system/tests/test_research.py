"""Strategy Research Engine: simulator correctness, causality, validation protocol, statistics, selector."""
import numpy as np
import pandas as pd
import pytest

from research import stats
from research.engine import Experiment, Split
from research.fastbt import Costs, simulate
from research.regime import STATES, classify
from research.small_capital import required_streak, simulate as challenge
from research.strategies import SPECS, Features, run_spec
from strategies.validated import ValidatedStrategy, select_for
from tests.conftest import load_csv, synthetic

ZERO = Costs(fee=0.0, spread_bps=0.0, slippage_bps=0.0, funding_8h=0.0)


def bars(closes, opens=None, highs=None, lows=None):
    c = np.asarray(closes, float)
    o = np.asarray(opens if opens is not None else c, float)
    return pd.DataFrame({"ts": np.arange(len(c)) * 3_600_000, "open": o, "high": highs if highs is not None else np.maximum(o, c),
                         "low": lows if lows is not None else np.minimum(o, c), "close": c, "volume": np.ones(len(c))})


def test_fill_at_next_open_no_lookahead():
    df = bars([100, 100, 110, 121], opens=[100, 100, 105, 115])
    sig = np.array([0, 1, 1, 1])                      # decided on close of bar 1
    r = simulate(df, sig, np.full(4, np.nan), np.full(4, np.nan), "1h", ZERO)
    # entry at bar 2 OPEN (105), not at bar 1 close: 105 -> 121 marked to market
    assert np.prod(1 + r.bar_ret) == pytest.approx(121 / 105)
    assert r.metrics["trades"] == 0                   # still open at the end


def test_costs_and_stop_first():
    df = bars([100, 100, 100, 100], opens=[100, 100, 100, 100], highs=[100, 100, 120, 100], lows=[100, 100, 90, 100])
    sig = np.array([1, 1, 1, 0])
    c = Costs(fee=0.001, spread_bps=0.0, slippage_bps=0.0, funding_8h=0.0)
    r = simulate(df, sig, np.full(4, 5.0), np.full(4, 10.0), "1h", c)
    t = r.trades.iloc[0]
    # stop (95) and target (110) both inside bar 2: the stop is assumed first
    assert t["entry_i"] == 1 and t["exit_i"] == 2
    assert t["ret"] == pytest.approx((1 - 0.001) * (1 + 95 / 100 - 1 - 0.001) - 1)


def test_reentry_after_stop_needs_fresh_signal():
    df = bars([100] * 6, highs=[100] * 6, lows=[100, 100, 90, 100, 100, 100])
    sig = np.ones(6, int)
    r = simulate(df, sig, np.full(6, 5.0), np.full(6, np.nan), "1h", ZERO)
    assert r.metrics["trades"] == 1                   # no immediate re-entry while the same signal persists


@pytest.mark.parametrize("name", list(SPECS))
def test_strategies_are_causal(name):
    df = load_csv("15m").reset_index(drop=True).head(1500)
    df["quote_volume"] = df["volume"] * df["close"]
    df["ref_close"] = df["close"].rolling(7, min_periods=1).mean() * 1.3   # a reference series for cross-market specs
    spec = SPECS[name]
    p = {k: (v[1] if v[0] != "cat" else v[1][0]) for k, v in spec.space.items()}
    p.update(stop_atr=2.0, tp_atr=0.0, side="both")
    full = run_spec(spec, Features(df, "15m"), p)[0]
    part = run_spec(spec, Features(df.head(1200), "15m"), p)[0]
    assert np.array_equal(full[:1200], part)          # a value at t never changes when later bars arrive


def test_regime_classifier_causal_and_complete():
    df = load_csv("1h").reset_index(drop=True)
    r = classify(df)
    assert set(r.unique()) <= set(STATES) | {"unknown"}
    assert classify(df.head(2000)).equals(r.head(2000))


def test_random_walk_is_rejected_and_holdout_untouched():
    df = synthetic(6000, seed=7, tf_min=60).reset_index(drop=True)
    res = Experiment("trend_following", "TEST/USDT", "1h", df, n_trials=15).execute(15)
    assert res["status"] == "rejected" and res["reasons"]
    if res["stage"] == "validation":
        assert res["holdout"] is None                 # failed validation -> holdout never evaluated


def test_split_is_chronological():
    s = Split.of(1000)
    assert s.dev == (0, 600) and s.val == (600, 800) and s.hold == (800, 1000)


def test_bootstrap_and_deflated_sharpe():
    rng = np.random.default_rng(0)
    b = stats.bootstrap_mean(rng.normal(0.01, 0.01, 300))
    assert b["lo"] > 0 and b["p"] < 0.01
    assert stats.bootstrap_mean(rng.normal(0.0, 0.01, 300))["lo"] < 0
    d = rng.normal(0.001, 0.01, 1000)
    few, many = stats.deflated_sharpe(d, 2, 0.002), stats.deflated_sharpe(d, 5000, 0.002)
    assert many["dsr"] < few["dsr"]                   # more trials -> higher bar
    assert stats.holm([0.001, 0.04, 0.5]) == [True, False, False]


def test_monte_carlo_reports_drawdown_distribution():
    mc = stats.monte_carlo(np.r_[np.full(60, 0.02), np.full(40, -0.02)])
    assert 0 < mc["dd_median"] < mc["dd_p95"] < 1 and mc["p_loss"] < 0.2


def test_selector_abstains_without_approved_strategy():
    assert select_for([], "trend_up")[0] == []
    v = ValidatedStrategy(1, "breakout", "1h", {}, ["trend_up"])
    assert select_for([v], "range") == ([], "no validated strategy for the current market state 'range'")
    assert select_for([v], "trend_up")[0] == [v]


def test_validated_strategy_signals_only_on_fresh_entry():
    from core.types import Direction, Regime
    from strategies.base import StrategyContext
    df = load_csv("1h")
    p = {"n": 20, "exit_n": 10, "vol_z": -9, "stop_atr": 2.0, "tp_atr": 0.0, "side": "long"}
    v = ValidatedStrategy(3, "breakout", "1h", p, ["trend_up"])
    seen = []
    for end in range(400, 900, 1):
        s = v.evaluate(StrategyContext("BTC/USDT", "1h", {"1h": df.iloc[:end]}, Regime.RANGE, None, None))
        if s.direction != Direction.FLAT:
            seen.append(end)
            assert s.stop_loss < s.entry < s.take_profit
    sig = run_spec(SPECS["breakout"], Features(df.iloc[:900].reset_index(drop=True), "1h"), p)[0]
    fresh = [i + 1 for i in range(399, 899) if sig[i] == 1 and sig[i - 1] != 1]
    assert seen == fresh and seen


def test_small_capital_zero_edge_never_reaches_10x_under_risk_cap():
    r = challenge(7, 6, 0.02, 1 / 3, 2.0, stop_pct=0.02, fee=0.0005, min_notional=1.0, n=2000)
    assert r["p_reach_target"] == 0.0
    assert required_streak(0.02) == 59


async def test_orderbook_study_detects_planted_signal_and_rejects_noise(db):
    from database.models import SnapshotRow
    from research.orderbook import study
    rng = np.random.default_rng(1)
    n = 2500
    imb = rng.uniform(-1, 1, n)
    mid = 100 * np.exp(np.cumsum(np.r_[0, imb[:-1]] * 0.004))       # next move follows the imbalance strongly
    noise = 100 * np.exp(np.cumsum(rng.normal(0, 0.001, n)))
    async with db.session() as s, s.begin():
        for i in range(n):
            for sym, m in (("SIG/USDT", mid[i]), ("NOISE/USDT", noise[i])):
                s.add(SnapshotRow(symbol=sym, ts=i * 1000, bid=m - 0.001, ask=m + 0.001, spread_bps=0.2,
                                  imbalance=float(imb[i]), bid_depth=10.0, ask_depth=10.0))
    r = (await study(db, horizon_s=1))["symbols"]
    assert r["SIG/USDT"]["verdict"] == "edge after costs" and r["SIG/USDT"]["ic"] > 0.5
    assert r["NOISE/USDT"]["verdict"].startswith("no edge")
