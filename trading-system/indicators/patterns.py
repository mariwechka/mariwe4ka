"""Market-state detectors on a frame produced by ta.compute_all. All look at rows <= t only."""
from __future__ import annotations

import numpy as np
import pandas as pd

from core.types import MarketSnapshot, Regime


def detect_regime(df: pd.DataFrame, adx_trend: float = 22.0, vol_pct: float = 0.9) -> Regime:
    if len(df) < 60 or pd.isna(df["adx"].iloc[-1]) or pd.isna(df["ema50"].iloc[-1]):
        return Regime.UNKNOWN
    last = df.iloc[-1]
    atrp = df["atr_pct"].dropna().tail(500)
    if len(atrp) > 50 and last["atr_pct"] >= atrp.quantile(vol_pct):
        return Regime.HIGH_VOLATILITY
    slope = df["ema50"].iloc[-1] / df["ema50"].iloc[-10] - 1
    if last["adx"] >= adx_trend:
        if last["close"] > last["ema50"] and slope > 0 and last["plus_di"] > last["minus_di"]:
            return Regime.TREND_UP
        if last["close"] < last["ema50"] and slope < 0 and last["minus_di"] > last["plus_di"]:
            return Regime.TREND_DOWN
    return Regime.RANGE


def breakout(df: pd.DataFrame, vol_z_min: float = 1.0) -> int:
    """+1 bullish breakout of prior 20-bar high, -1 bearish, 0 none (needs volume confirmation)."""
    last = df.iloc[-1]
    if pd.isna(last["hh20"]) or pd.isna(last["vol_z"]):
        return 0
    if last["close"] > last["hh20"] and last["vol_z"] >= vol_z_min:
        return 1
    if last["close"] < last["ll20"] and last["vol_z"] >= vol_z_min:
        return -1
    return 0


def false_breakout(df: pd.DataFrame) -> int:
    """Previous bar pierced the 20-bar range, current bar closed back inside.
    Returns -1 for a failed upside breakout (bearish), +1 for a failed downside one."""
    if len(df) < 3:
        return 0
    prev, last = df.iloc[-2], df.iloc[-1]
    if pd.isna(prev["hh20"]):
        return 0
    if prev["high"] > prev["hh20"] and last["close"] < prev["hh20"]:
        return -1
    if prev["low"] < prev["ll20"] and last["close"] > prev["ll20"]:
        return 1
    return 0


def _confirmed_pivots(s: pd.Series, k: int, kind: str) -> list[int]:
    a = s.to_numpy()
    idx = []
    for i in range(k, len(a) - k):
        w = a[i - k:i + k + 1]
        if np.isnan(w).any():
            continue
        if (kind == "high" and a[i] == w.max()) or (kind == "low" and a[i] == w.min()):
            idx.append(i)
    return idx


def divergence(df: pd.DataFrame, lookback: int = 60, k: int = 3) -> int:
    """Regular RSI divergence between the last two confirmed pivots.
    +1 bullish (price lower low, RSI higher low), -1 bearish, 0 none."""
    w = df.tail(lookback)
    lows = _confirmed_pivots(w["low"], k, "low")
    highs = _confirmed_pivots(w["high"], k, "high")
    if len(lows) >= 2:
        a, b = lows[-2], lows[-1]
        if w["low"].iloc[b] < w["low"].iloc[a] and w["rsi"].iloc[b] > w["rsi"].iloc[a] and len(w) - 1 - b <= 2 * k:
            return 1
    if len(highs) >= 2:
        a, b = highs[-2], highs[-1]
        if w["high"].iloc[b] > w["high"].iloc[a] and w["rsi"].iloc[b] < w["rsi"].iloc[a] and len(w) - 1 - b <= 2 * k:
            return -1
    return 0


def volume_anomaly(df: pd.DataFrame, z: float = 3.0) -> bool:
    v = df["vol_z"].iloc[-1]
    return bool(pd.notna(v) and abs(v) >= z)


def high_volatility(df: pd.DataFrame, pct: float = 0.9) -> bool:
    atrp = df["atr_pct"].dropna().tail(500)
    return len(atrp) > 50 and bool(atrp.iloc[-1] >= atrp.quantile(pct))


def low_liquidity(snap: MarketSnapshot | None, order_notional: float, max_spread_bps: float, min_depth_mult: float = 5.0) -> list[str]:
    """Reasons liquidity is insufficient for an order of `order_notional` (quote ccy). Empty = OK."""
    if snap is None:
        return ["no order book snapshot"]
    issues = []
    if snap.spread_bps > max_spread_bps:
        issues.append(f"spread {snap.spread_bps:.1f}bps > {max_spread_bps}bps")
    depth = min(snap.bid_depth, snap.ask_depth)
    if depth < order_notional * min_depth_mult:
        issues.append(f"book depth {depth:.0f} < {min_depth_mult}x order {order_notional:.0f}")
    return issues


def summarize(df: pd.DataFrame) -> dict:
    return {
        "regime": str(detect_regime(df)),
        "breakout": breakout(df),
        "false_breakout": false_breakout(df),
        "divergence": divergence(df),
        "volume_anomaly": volume_anomaly(df),
        "high_volatility": high_volatility(df),
    }
