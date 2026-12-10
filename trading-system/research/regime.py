"""Market state classifier (vectorised, causal: every value uses only bars up to and including t).

States, in priority order: anomaly > illiquid > high_volatility > trend_up / trend_down > low_volatility > range.
Used by the research engine (per-regime statistics) and by the live strategy selector.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from indicators import ta

STATES = ["trend_up", "trend_down", "range", "high_volatility", "low_volatility", "illiquid", "anomaly"]


def classify(df: pd.DataFrame, adx_trend: float = 22.0, vol_hi: float = 0.9, vol_lo: float = 0.2,
             window: int = 500, min_quote_volume: float = 0.0) -> pd.Series:
    c = df["close"]
    a = ta.atr(df, 14) / c
    ad = ta.adx(df, 14)
    e50 = ta.ema(c, 50)
    slope = e50 / e50.shift(10) - 1
    lr = np.log(c).diff()
    ret_z = (lr / lr.rolling(100, min_periods=50).std().shift(1)).abs()
    lv = np.log1p(df["volume"])
    vol_z = (lv - lv.rolling(100, min_periods=50).mean().shift(1)) / lv.rolling(100, min_periods=50).std().shift(1)
    qv = df["quote_volume"] if "quote_volume" in df else df["volume"] * c
    qv20 = qv.rolling(20, min_periods=10).mean()
    qv_med = qv.rolling(window, min_periods=100).median()
    a_hi = a.rolling(window, min_periods=100).quantile(vol_hi)
    a_lo = a.rolling(window, min_periods=100).quantile(vol_lo)

    out = np.full(len(df), "range", dtype=object)
    out[((a <= a_lo)).to_numpy()] = "low_volatility"
    up = (ad["adx"] >= adx_trend) & (c > e50) & (slope > 0) & (ad["plus_di"] > ad["minus_di"])
    dn = (ad["adx"] >= adx_trend) & (c < e50) & (slope < 0) & (ad["minus_di"] > ad["plus_di"])
    out[up.to_numpy()] = "trend_up"
    out[dn.to_numpy()] = "trend_down"
    out[(a >= a_hi).to_numpy()] = "high_volatility"
    illiq = (qv20 < 0.25 * qv_med) | (qv20 < min_quote_volume)
    out[illiq.to_numpy()] = "illiquid"
    anom = (ret_z > 6) | (vol_z > 6) | (df["volume"] <= 0)
    out[anom.to_numpy()] = "anomaly"
    warm = (ad["adx"].isna() | e50.isna() | a_hi.isna()).to_numpy()
    out[warm] = "unknown"
    return pd.Series(out, index=df.index, name="regime")


def current(df: pd.DataFrame, **kw) -> str:
    return str(classify(df.tail(800).reset_index(drop=True), **kw).iat[-1]) if len(df) else "unknown"


def study(df: pd.DataFrame, tf_seconds: int) -> dict:
    """Share of time, forward return and volatility per market state (do the states carry information?)."""
    r = classify(df)
    fwd = df["close"].shift(-1) / df["close"] - 1
    per_year = 365 * 86400 / tf_seconds
    out = {}
    for s, g in fwd.groupby(r):
        g = g.dropna()
        out[s] = {"share": float(len(g) / len(r)), "fwd_mean_bps": float(g.mean() * 1e4),
                  "fwd_t": float(g.mean() / (g.std() / np.sqrt(len(g)))) if len(g) > 2 and g.std() > 0 else 0.0,
                  "ann_vol": float(g.std() * np.sqrt(per_year))}
    return out
