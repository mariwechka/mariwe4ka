"""Technical indicators on an OHLCV DataFrame (columns open, high, low, close, volume;
UTC DatetimeIndex). Every function is causal: the value at row t depends only on rows <= t.
tests/test_indicators.py checks this by recomputing on truncated data.
"""
from __future__ import annotations

import numpy as np
import pandas as pd


def sma(s: pd.Series, n: int) -> pd.Series:
    return s.rolling(n, min_periods=n).mean()


def ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False, min_periods=n).mean()


def _wilder(s: pd.Series, n: int) -> pd.Series:
    """Wilder smoothing seeded with the SMA of the first n values (the textbook definition).
    NaNs after the seed carry the previous value forward."""
    v = s.to_numpy(dtype=float)
    out = np.full(len(v), np.nan)
    idx = np.flatnonzero(~np.isnan(v))
    if len(idx) >= n:
        start = idx[n - 1]
        prev = np.nanmean(v[idx[0]:start + 1])
        out[start] = prev
        for i in range(start + 1, len(v)):
            if not np.isnan(v[i]):
                prev = (prev * (n - 1) + v[i]) / n
            out[i] = prev
    return pd.Series(out, index=s.index)


def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    d = close.diff()
    gain = _wilder(d.clip(lower=0), n)
    loss = _wilder(-d.clip(upper=0), n)
    rs = gain / loss.replace(0, np.nan)
    out = 100 - 100 / (1 + rs)
    return out.where(loss != 0, 100.0).where(gain.notna())


def macd(close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> pd.DataFrame:
    line = ema(close, fast) - ema(close, slow)
    sig = line.ewm(span=signal, adjust=False, min_periods=signal).mean()
    return pd.DataFrame({"macd": line, "macd_signal": sig, "macd_hist": line - sig})


def bollinger(close: pd.Series, n: int = 20, k: float = 2.0) -> pd.DataFrame:
    mid = sma(close, n)
    sd = close.rolling(n, min_periods=n).std(ddof=0)
    up, lo = mid + k * sd, mid - k * sd
    return pd.DataFrame({"bb_mid": mid, "bb_up": up, "bb_lo": lo,
                         "bb_pct": (close - lo) / (up - lo), "bb_width": (up - lo) / mid})


def true_range(df: pd.DataFrame) -> pd.Series:
    pc = df["close"].shift()
    return pd.concat([df["high"] - df["low"], (df["high"] - pc).abs(), (df["low"] - pc).abs()], axis=1).max(axis=1)


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    return _wilder(true_range(df), n)


def adx(df: pd.DataFrame, n: int = 14) -> pd.DataFrame:
    up = df["high"].diff()
    down = -df["low"].diff()
    plus_dm = up.where((up > down) & (up > 0), 0.0)
    minus_dm = down.where((down > up) & (down > 0), 0.0)
    tr = _wilder(true_range(df), n)
    pdi = 100 * _wilder(plus_dm, n) / tr
    mdi = 100 * _wilder(minus_dm, n) / tr
    dx = 100 * (pdi - mdi).abs() / (pdi + mdi).replace(0, np.nan)
    return pd.DataFrame({"adx": _wilder(dx, n), "plus_di": pdi, "minus_di": mdi})


def vwap(df: pd.DataFrame) -> pd.Series:
    """Session VWAP, reset each UTC day."""
    tp = (df["high"] + df["low"] + df["close"]) / 3
    day = df.index.floor("D")
    pv = (tp * df["volume"]).groupby(day).cumsum()
    vol = df["volume"].groupby(day).cumsum()
    return pv / vol.replace(0, np.nan)


def stoch_rsi(close: pd.Series, n: int = 14, k: int = 3, d: int = 3) -> pd.DataFrame:
    r = rsi(close, n)
    lo, hi = r.rolling(n, min_periods=n).min(), r.rolling(n, min_periods=n).max()
    raw = (r - lo) / (hi - lo).replace(0, np.nan)
    kk = raw.rolling(k, min_periods=k).mean() * 100
    return pd.DataFrame({"stoch_k": kk, "stoch_d": kk.rolling(d, min_periods=d).mean()})


def obv(df: pd.DataFrame) -> pd.Series:
    return (np.sign(df["close"].diff()).fillna(0) * df["volume"]).cumsum()


def volume_profile(df: pd.DataFrame, bins: int = 24, value_area: float = 0.7) -> dict:
    """Volume-by-price for the window passed in. Returns POC and value area bounds."""
    if len(df) < 2 or df["volume"].sum() <= 0:
        return {"poc": None, "vah": None, "val": None, "levels": []}
    tp = ((df["high"] + df["low"] + df["close"]) / 3).to_numpy()
    hist, edges = np.histogram(tp, bins=bins, weights=df["volume"].to_numpy())
    centers = (edges[:-1] + edges[1:]) / 2
    poc_i = int(hist.argmax())
    order = np.argsort(hist)[::-1]
    cum, chosen = 0.0, []
    for i in order:
        chosen.append(i)
        cum += hist[i]
        if cum >= value_area * hist.sum():
            break
    return {"poc": float(centers[poc_i]), "vah": float(centers[max(chosen)]), "val": float(centers[min(chosen)]),
            "levels": [{"price": float(c), "volume": float(v)} for c, v in zip(centers, hist)]}


def support_resistance(df: pd.DataFrame, left: int = 3, right: int = 3, tol: float = 0.003, max_levels: int = 6) -> dict:
    """Pivot highs/lows clustered into levels. A pivot at bar i needs `right` later bars, so
    it is only used once confirmed: from the last row's perspective pivots end at len-1-right."""
    h, lo = df["high"].to_numpy(), df["low"].to_numpy()
    n = len(df)
    highs, lows = [], []
    for i in range(left, n - right):
        if h[i] == h[i - left:i + right + 1].max():
            highs.append(h[i])
        if lo[i] == lo[i - left:i + right + 1].min():
            lows.append(lo[i])

    def cluster(vals: list[float]) -> list[dict]:
        out: list[dict] = []
        for v in sorted(vals):
            if out and abs(v - out[-1]["price"]) / out[-1]["price"] <= tol:
                c = out[-1]
                c["price"] = (c["price"] * c["touches"] + v) / (c["touches"] + 1)
                c["touches"] += 1
            else:
                out.append({"price": float(v), "touches": 1})
        return sorted(out, key=lambda c: -c["touches"])[:max_levels]

    price = float(df["close"].iloc[-1]) if n else 0.0
    levels = cluster(highs + lows)
    return {"support": sorted([l for l in levels if l["price"] < price], key=lambda l: -l["price"]),
            "resistance": sorted([l for l in levels if l["price"] >= price], key=lambda l: l["price"])}


def compute_all(df: pd.DataFrame) -> pd.DataFrame:
    """Return a copy of df with all row-wise indicators attached."""
    out = df.copy()
    c = out["close"]
    for n in (9, 21, 50, 200):
        out[f"ema{n}"] = ema(c, n)
    out["sma20"] = sma(c, 20)
    out["sma50"] = sma(c, 50)
    out["rsi"] = rsi(c)
    out = out.join(macd(c)).join(bollinger(c)).join(adx(out)).join(stoch_rsi(c))
    out["atr"] = atr(out)
    out["atr_pct"] = out["atr"] / c
    out["vwap"] = vwap(out)
    out["obv"] = obv(out)
    out["ret1"] = c.pct_change()
    out["volatility"] = out["ret1"].rolling(20, min_periods=20).std()
    vm = out["volume"].rolling(20, min_periods=20).mean()
    vs = out["volume"].rolling(20, min_periods=20).std(ddof=0)
    out["vol_z"] = (out["volume"] - vm) / vs.replace(0, np.nan)
    out["hh20"] = out["high"].rolling(20, min_periods=20).max().shift(1)  # prior 20 bars, excludes current
    out["ll20"] = out["low"].rolling(20, min_periods=20).min().shift(1)
    return out
