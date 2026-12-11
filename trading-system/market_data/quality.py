"""Data validation. A decision is only allowed when these return no issues."""
from __future__ import annotations

import numpy as np
import pandas as pd

from core.types import TF_SECONDS, MarketSnapshot


def drop_unclosed(df: pd.DataFrame, tf: str, now_ms: int) -> pd.DataFrame:
    """Remove the still-forming candle: a candle is closed once ts + tf <= now."""
    if df.empty:
        return df
    return df[df["ts"] + TF_SECONDS[tf] * 1000 <= now_ms]


def merge_candles(old: pd.DataFrame, new: pd.DataFrame, keep: int) -> pd.DataFrame:
    """Union, newest version of a duplicate timestamp wins, sorted, last `keep` rows."""
    if old is None or old.empty:
        df = new
    else:
        df = pd.concat([old, new])
        df = df[~df.index.duplicated(keep="last")]
    return df.sort_index().tail(keep)


def find_gaps(df: pd.DataFrame, tf: str) -> list[tuple[int, int]]:
    """(from_ts, to_ts) pairs of missing ranges, exclusive of the bounding candles."""
    if len(df) < 2:
        return []
    step = TF_SECONDS[tf] * 1000
    ts = df["ts"].to_numpy()
    d = np.diff(ts)
    return [(int(ts[i] + step), int(ts[i + 1] - step)) for i in np.where(d > step)[0]]


def validate_candles(df: pd.DataFrame, tf: str, now_ms: int, window: int = 100, min_bars: int = 60,
                     max_lag_bars: float = 1.5) -> list[str]:
    issues: list[str] = []
    if df is None or len(df) < min_bars:
        return [f"{tf}: only {0 if df is None else len(df)} candles (need {min_bars})"]
    w = df.tail(window)
    step = TF_SECONDS[tf] * 1000
    if w["ts"].duplicated().any():
        issues.append(f"{tf}: duplicate candles")
    if not w["ts"].is_monotonic_increasing:
        issues.append(f"{tf}: candles out of order")
    gaps = find_gaps(w, tf)
    if gaps:
        issues.append(f"{tf}: {len(gaps)} gap(s) in last {window} bars")
    vals = w[["open", "high", "low", "close", "volume"]]
    if vals.isna().any().any() or not np.isfinite(vals.to_numpy()).all():
        issues.append(f"{tf}: NaN/inf values")
    bad = (w["low"] > w[["open", "close"]].min(axis=1)) | (w["high"] < w[["open", "close"]].max(axis=1)) | (w["volume"] < 0) | (w["low"] <= 0)
    if bad.any():
        issues.append(f"{tf}: {int(bad.sum())} corrupted candle(s) (OHLC inconsistent)")
    lag = (now_ms - (int(w["ts"].iloc[-1]) + step)) / step
    if lag < 0:
        issues.append(f"{tf}: latest candle is still open")
    elif lag > max_lag_bars:
        issues.append(f"{tf}: stale, last closed candle is {lag:.1f} bars behind")
    return issues


def validate_snapshot(s: MarketSnapshot | None, now_ms: int, max_age_s: float) -> list[str]:
    if s is None:
        return ["no live quote"]
    issues = []
    if s.ts < 1e12 or s.age_s(now_ms) < -2:
        issues.append("missing or future quote timestamp")
    elif s.age_s(now_ms) > max_age_s:
        issues.append(f"quote stale ({s.age_s(now_ms):.0f}s > {max_age_s}s)")
    if not (np.isfinite(s.bid) and np.isfinite(s.ask) and 0 < s.bid <= s.ask):
        issues.append("crossed or invalid quote")
    return issues
