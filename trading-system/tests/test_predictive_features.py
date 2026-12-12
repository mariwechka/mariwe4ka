import numpy as np
import pandas as pd
import pytest

from research.predictive.features import ALL_FEATURES, FAMILIES, MINUTE, build, grid, labels, single

START = 1_790_000_000_000 // MINUTE * MINUTE


def bars(n, seed=0, drift=0.):
    rng = np.random.default_rng(seed)
    close = 100 * np.exp(np.cumsum(rng.normal(drift, .001, n)))
    open_ = np.r_[close[0], close[:-1]]
    high = np.maximum(open_, close) * (1 + rng.uniform(0, .0005, n))
    low = np.minimum(open_, close) * (1 - rng.uniform(0, .0005, n))
    volume = rng.uniform(1, 5, n)
    ts = START + np.arange(n) * MINUTE
    okx = pd.DataFrame(dict(ts=ts, open=open_, high=high, low=low, close=close, volume=volume, quote_volume=volume * close))
    binance = pd.DataFrame(dict(ts=ts, open=open_, high=high, low=low, close=close * 1.0001, volume=volume,
                                quote_volume=volume * close, trades=rng.integers(5, 50, n),
                                taker_buy_base=volume * rng.uniform(0, 1, n)))
    return okx, binance


def test_features_are_causal():
    """Values at time t must not change when later bars are appended."""
    okx, binance = bars(2000)
    full = build({"BTC-USDT": okx, "ETH-USDT": bars(2000, 1)[0]},
                 {"BTC-USDT": binance, "ETH-USDT": bars(2000, 1)[1]})["BTC-USDT"]
    cut = 1700
    short = build({"BTC-USDT": okx.iloc[:cut], "ETH-USDT": bars(2000, 1)[0].iloc[:cut]},
                  {"BTC-USDT": binance.iloc[:cut], "ETH-USDT": bars(2000, 1)[1].iloc[:cut]})["BTC-USDT"]
    a, b = full.loc[short.index, ALL_FEATURES], short[ALL_FEATURES]
    pd.testing.assert_frame_equal(a, b, check_exact=False, rtol=1e-9, atol=1e-12)
    assert (full.loc[short.index, "regime"].fillna("") == short["regime"].fillna("")).all()


def test_every_family_is_finite_after_warmup():
    okx, binance = bars(2000)
    f = build({"BTC-USDT": okx, "ETH-USDT": bars(2000, 2)[0]}, {"BTC-USDT": binance, "ETH-USDT": bars(2000, 2)[1]})["BTC-USDT"]
    tail = f.iloc[1500:]
    for family, cols in FAMILIES.items():
        assert np.isfinite(tail[cols].to_numpy(float)).all(), family
    assert tail["regime"].notna().all()


def test_gap_is_not_forward_filled():
    okx, _ = bars(300)
    okx = okx.drop(index=range(200, 205))
    g = grid(okx)
    f = single(g)
    assert np.isnan(f.loc[START + 202 * MINUTE, "roc1"])
    assert np.isnan(f.loc[START + 210 * MINUTE, "rv15"])  # 15-bar window still contains the gap
    assert np.isnan(f.loc[START + 220 * MINUTE, "vwap60_gap"])


def test_labels_use_next_open_and_open_after_horizon():
    okx = grid(pd.DataFrame(dict(ts=START + np.arange(6) * MINUTE, open=[1, 2, 3, 3, 1, 5.],
                                 high=5., low=.5, close=1., volume=1., quote_volume=1.)))
    y, flat = labels(okx, 1)
    # row 0: entry open[1]=2, exit open[2]=3 -> UP; row 1: 3 -> 3 FLAT; row 2: 3 -> 1 DOWN; last rows unavailable
    assert y.iloc[0] == 1 and np.isnan(y.iloc[1]) and flat.iloc[1] and y.iloc[2] == 0
    assert np.isnan(y.iloc[-1]) and not flat.iloc[-1]


def test_known_indicator_values():
    okx = grid(pd.DataFrame(dict(ts=START + np.arange(100) * MINUTE, open=np.arange(100) + 100.,
                                 high=np.arange(100) + 100.5, low=np.arange(100) + 99.5, close=np.arange(100) + 100.,
                                 volume=1., quote_volume=1.)))
    f = single(okx)
    assert f["rsi"].iloc[-1] == pytest.approx(100)  # only gains
    assert f["structure"].iloc[-1] == 2              # higher highs and higher lows
    assert f["roc1"].iloc[-1] == pytest.approx(np.log(199 / 198))
    assert f["breakout"].iloc[-1] == 1
