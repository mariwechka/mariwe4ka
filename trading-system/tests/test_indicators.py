import numpy as np
import pandas as pd
import pytest

from indicators import patterns, ta
from core.types import Regime
from tests.conftest import synthetic


def test_sma_ema_basic():
    s = pd.Series([1.0, 2, 3, 4, 5])
    assert ta.sma(s, 3).tolist()[2:] == [2.0, 3.0, 4.0]
    e = ta.ema(s, 3)
    assert np.isnan(e.iloc[1]) and e.iloc[-1] == pytest.approx(4.0625)


def test_rsi_extremes_and_range(btc15):
    up = pd.Series(np.arange(1.0, 60.0))
    assert ta.rsi(up).iloc[-1] == 100.0
    r = ta.rsi(btc15["close"]).dropna()
    assert r.between(0, 100).all()


def test_rsi_matches_wilder_reference():
    # classic Wilder example series (14-period), first RSI ~ 70.53
    closes = [44.34, 44.09, 44.15, 43.61, 44.33, 44.83, 45.10, 45.42, 45.84, 46.08, 45.89, 46.03, 45.61, 46.28, 46.28]
    assert ta.rsi(pd.Series(closes)).iloc[-1] == pytest.approx(70.46, abs=0.1)


def test_bollinger_atr_adx_shapes(btc15):
    df = ta.compute_all(btc15)
    last = df.iloc[-1]
    assert last["bb_lo"] < last["bb_mid"] < last["bb_up"]
    assert last["atr"] > 0 and 0 <= last["adx"] <= 100
    assert 0 <= last["stoch_k"] <= 100
    assert (df["vwap"].dropna() > 0).all()


def test_indicators_are_causal(btc15):
    """No look-ahead: value at row k is identical whether or not later rows exist."""
    full = ta.compute_all(btc15)
    for k in (300, 1000, 2500):
        part = ta.compute_all(btc15.iloc[:k])
        a, b = part.iloc[-1], full.iloc[k - 1]
        for col in part.columns:
            if pd.isna(a[col]):
                assert pd.isna(b[col]), col
            else:
                assert a[col] == pytest.approx(b[col], rel=1e-9, abs=1e-9), col


def test_volume_profile_and_levels(btc15):
    vp = ta.volume_profile(btc15.tail(200))
    assert vp["val"] <= vp["poc"] <= vp["vah"]
    lv = ta.support_resistance(btc15.tail(200))
    price = btc15["close"].iloc[-1]
    assert all(l["price"] < price for l in lv["support"])
    assert all(l["price"] >= price for l in lv["resistance"])


def test_levels_ignore_unconfirmed_pivots():
    df = synthetic(100, seed=3)
    df.iloc[-1, df.columns.get_loc("high")] = df["high"].max() * 2   # spike on the last bar
    lv = ta.support_resistance(df, right=3)
    assert all(l["price"] < df["high"].iloc[-1] for l in lv["resistance"] + lv["support"])


def test_regime_detection():
    up = ta.compute_all(synthetic(400, drift=0.004, vol=0.004, seed=2))
    down = ta.compute_all(synthetic(400, drift=-0.004, vol=0.004, seed=2))
    assert patterns.detect_regime(up) == Regime.TREND_UP
    assert patterns.detect_regime(down) == Regime.TREND_DOWN
    assert patterns.detect_regime(up.head(30)) == Regime.UNKNOWN


def test_breakout_and_false_breakout():
    df = synthetic(120, vol=0.002, seed=4)
    df.loc[df.index[-1], ["close", "high"]] = df["high"].iloc[-21:-1].max() * 1.02
    df.loc[df.index[-1], "volume"] = 1000
    x = ta.compute_all(df)
    assert patterns.breakout(x) == 1
    df2 = df.copy()
    df2 = pd.concat([df2, df2.iloc[[-1]]])
    df2.index = df2.index[:-1].append(pd.DatetimeIndex([df2.index[-1] + pd.Timedelta("15min")]))
    df2["ts"] = df2.index.asi8 // 1_000_000
    df2.loc[df2.index[-1], ["open", "high", "low", "close"]] = df["close"].iloc[-21:-1].mean()
    assert patterns.false_breakout(ta.compute_all(df2)) == -1


def test_volume_anomaly():
    df = synthetic(100)
    df.loc[df.index[-1], "volume"] = 10_000
    assert patterns.volume_anomaly(ta.compute_all(df))


def test_low_liquidity():
    from core.types import MarketSnapshot
    s = MarketSnapshot("X", 0, 99, 101, 100, 1000, 1000)
    issues = patterns.low_liquidity(s, 500, max_spread_bps=10)
    assert any("spread" in i for i in issues) and any("depth" in i for i in issues)
