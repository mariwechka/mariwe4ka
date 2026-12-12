"""Causal minute features, market regimes and contract labels for stage 38.

Time convention. A bar stamped `ts` covers [ts, ts+60s) and is closed at ts+60s. The decision for row `ts` is
taken at ts+60s and may use bars up to and including `ts`. The contract enters at the first tick after the
decision, approximated by the open of bar ts+60s, and settles h minutes later, approximated by the open of bar
ts+60s+h*60s. Missing minutes stay missing (no forward fill), so a gap removes the affected samples.
"""
import numpy as np
import pandas as pd

MINUTE = 60_000
HORIZONS = (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 15)

FAMILIES = {
    "trend": ["ema_gap_9_21", "ema_slope_21", "sma_gap_20", "macd_hist", "adx", "di_diff", "structure", "structure_change"],
    "momentum": ["rsi", "stoch_rsi", "roc1", "roc3", "roc5", "roc15", "roc60", "accel", "divergence", "momentum_fade"],
    "volatility": ["atr_rel", "bb_width", "bb_pos", "keltner_pos", "rv15", "rv60", "squeeze", "range_expansion"],
    "volume": ["vwap60_gap", "obv_slope15", "volume_ratio", "volume_z"],
    "flow": ["delta1", "delta5", "delta15", "cvd60", "trade_intensity"],
    "structure": ["dist_high_atr", "dist_low_atr", "breakout", "false_breakout", "retest", "consolidation",
                  "exhaustion", "pullback"],
    "cross": ["peer_roc5", "peer_roc15", "venue_lead1", "basis_change5"],
    "time": ["hour_sin", "hour_cos"],
}
ALL_FEATURES = [f for cols in FAMILIES.values() for f in cols]
REGIMES = ("low_liquidity", "high_volatility", "strong_impulse", "uptrend", "downtrend", "correction",
           "reversal", "range", "transition")


def grid(frame, start=None, end=None):
    """Reindex to a full minute grid; absent minutes become NaN rows."""
    frame = frame.set_index("ts")
    lo = frame.index.min() if start is None else start
    hi = frame.index.max() if end is None else end - MINUTE
    return frame.reindex(pd.RangeIndex(lo, hi + MINUTE, MINUTE, name="ts"))


def _wilder(series, n):
    return series.ewm(alpha=1 / n, adjust=False, min_periods=n).mean()


def _rsi(close, n=14):
    diff = close.diff()
    up, down = _wilder(diff.clip(lower=0), n), _wilder(-diff.clip(upper=0), n)
    return (100 * up / (up + down)).where(up + down > 0, 50.)


def single(okx, binance=None):
    """Features of one instrument from its OKX grid (and optional Binance grid on the same index)."""
    o, h, l, c, v = (okx[k] for k in ("open", "high", "low", "close", "volume"))
    out = pd.DataFrame(index=okx.index)
    lc = np.log(c)
    r1 = lc.diff()
    ema = {n: c.ewm(span=n, adjust=False, min_periods=n).mean() for n in (9, 12, 20, 21, 26)}
    sma20, std20 = c.rolling(20).mean(), c.rolling(20).std()
    prev_c = c.shift()
    tr = pd.concat([h - l, (h - prev_c).abs(), (l - prev_c).abs()], axis=1).max(axis=1, skipna=False)
    atr = _wilder(tr, 14)
    # Trend
    out["ema_gap_9_21"] = ema[9] / ema[21] - 1
    out["ema_slope_21"] = ema[21] / ema[21].shift(5) - 1
    out["sma_gap_20"] = c / sma20 - 1
    macd = ema[12] - ema[26]
    out["macd_hist"] = (macd - macd.ewm(span=9, adjust=False, min_periods=9).mean()) / c
    up_move, down_move = h.diff(), -l.diff()
    plus_dm = up_move.where((up_move > down_move) & (up_move > 0), 0.).where(up_move.notna())
    minus_dm = down_move.where((down_move > up_move) & (down_move > 0), 0.).where(down_move.notna())
    plus_di, minus_di = 100 * _wilder(plus_dm, 14) / atr, 100 * _wilder(minus_dm, 14) / atr
    dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)
    out["adx"] = _wilder(dx, 14)
    out["di_diff"] = (plus_di - minus_di) / 100
    hi_a, hi_b = h.rolling(15).max(), h.shift(15).rolling(15).max()
    lo_a, lo_b = l.rolling(15).min(), l.shift(15).rolling(15).min()
    structure = ((hi_a > hi_b).astype(float) + (lo_a > lo_b) - (hi_a < hi_b) - (lo_a < lo_b))
    out["structure"] = structure.where(hi_b.notna() & lo_b.notna())  # +2 HH/HL ... -2 LH/LL
    out["structure_change"] = out["structure"] - out["structure"].shift(15)
    # Momentum
    rsi = _rsi(c)
    out["rsi"] = rsi
    rmin, rmax = rsi.rolling(14).min(), rsi.rolling(14).max()
    out["stoch_rsi"] = ((rsi - rmin) / (rmax - rmin)).where(rmax > rmin, .5).where(rmax.notna())
    for n in (1, 3, 5, 15, 60):
        out[f"roc{n}"] = lc.diff(n)
    out["accel"] = out["roc1"] - out["roc5"] / 5
    rsi_change = rsi - rsi.shift(15)
    diverge = np.sign(out["roc15"]) * np.sign(rsi_change) < 0
    out["divergence"] = (-np.sign(out["roc15"])).where(diverge, 0.).where(rsi_change.notna() & out["roc15"].notna())
    out["momentum_fade"] = out["roc5"].abs() - out["roc15"].abs() / 3
    # Volatility
    out["atr_rel"] = atr / c
    out["bb_width"] = 4 * std20 / sma20
    out["bb_pos"] = ((c - sma20) / (2 * std20)).where(std20 > 0, 0.)
    out["keltner_pos"] = ((c - ema[20]) / (2 * atr)).where(atr > 0, 0.)
    out["rv15"], out["rv60"] = r1.rolling(15).std(), r1.rolling(60).std()
    out["squeeze"] = (std20 / atr).where(atr > 0)
    out["range_expansion"] = (tr.rolling(5).mean() / tr.rolling(60).mean()).where(tr.rolling(60).mean() > 0)
    # Volume (settlement venue)
    typical = (h + l + c) / 3
    vwap = (typical * v).rolling(60).sum() / v.rolling(60).sum()
    out["vwap60_gap"] = (c / vwap - 1).where(v.rolling(60).sum() > 0)
    obv = (np.sign(r1) * v).cumsum()
    out["obv_slope15"] = ((obv - obv.shift(15)) / v.rolling(60).sum()).where(v.rolling(60).sum() > 0)
    out["volume_ratio"] = np.log1p(v) - np.log1p(v.rolling(60).mean())
    mean_day, std_day = v.rolling(1440, min_periods=720).mean(), v.rolling(1440, min_periods=720).std()
    out["volume_z"] = ((v - mean_day) / std_day).where(std_day > 0)
    # Aggressive flow from Binance taker-buy volume (feature only)
    if binance is not None:
        bv, tb = binance["volume"], binance["taker_buy_base"]
        signed = 2 * tb - bv
        out["delta1"] = (signed / bv).where(bv > 0)
        for n in (5, 15):
            out[f"delta{n}"] = (signed.rolling(n).sum() / bv.rolling(n).sum()).where(bv.rolling(n).sum() > 0)
        out["cvd60"] = (signed.rolling(60).sum() / bv.rolling(60).sum()).where(bv.rolling(60).sum() > 0)
        trades = binance["trades"].astype(float)
        out["trade_intensity"] = np.log1p(trades) - np.log1p(trades.rolling(60).mean())
        blc = np.log(binance["close"])
        out["venue_lead1"] = blc.diff() - r1
        basis = blc - lc
        out["basis_change5"] = basis - basis.shift(5)
    else:
        for name in FAMILIES["flow"] + ["venue_lead1", "basis_change5"]:
            out[name] = np.nan
    # Market structure
    atr_abs = atr.replace(0, np.nan)
    hi60, lo60 = h.shift().rolling(60).max(), l.shift().rolling(60).min()
    hi30, lo30 = h.shift().rolling(30).max(), l.shift().rolling(30).min()
    out["dist_high_atr"] = (hi60 - c) / atr_abs
    out["dist_low_atr"] = (c - lo60) / atr_abs
    brk_up, brk_dn = c > hi30, c < lo30
    out["breakout"] = (brk_up.astype(float) - brk_dn).where(hi30.notna())
    out["false_breakout"] = (((h > hi30) & ~brk_up).astype(float) - ((l < lo30) & ~brk_dn)).where(hi30.notna())
    level_up = hi30.where(brk_up).ffill(limit=10)
    level_dn = lo30.where(brk_dn).ffill(limit=10)
    retest_up = (l <= level_up + .25 * atr) & (c > level_up) & ~brk_up
    retest_dn = (h >= level_dn - .25 * atr) & (c < level_dn) & ~brk_dn
    out["retest"] = (retest_up.astype(float) - retest_dn).where(hi30.notna())
    out["consolidation"] = (hi60 - lo60) / atr_abs
    sign = np.sign(c - o)
    run = sign.groupby((sign != sign.shift()).cumsum()).cumcount() + 1
    out["exhaustion"] = (sign * run).where(c.notna())
    out["pullback"] = (np.sign(out["roc15"]) * (np.sign(out["roc3"]) != np.sign(out["roc15"]))).where(out["roc15"].notna())
    # Time of day (UTC), decision time = ts + 1 minute
    minutes = ((okx.index.to_numpy() + MINUTE) // MINUTE) % 1440
    out["hour_sin"], out["hour_cos"] = np.sin(2 * np.pi * minutes / 1440), np.cos(2 * np.pi * minutes / 1440)
    return out


def with_peers(features):
    """Cross-market inputs: BTC leads the others; ETH stands in as BTC's peer."""
    for symbol, frame in features.items():
        peer = "ETH-USDT" if symbol == "BTC-USDT" else "BTC-USDT"
        if peer in features:
            frame["peer_roc5"] = features[peer]["roc5"].reindex(frame.index)
            frame["peer_roc15"] = features[peer]["roc15"].reindex(frame.index)
        else:
            frame["peer_roc5"] = frame["peer_roc15"] = np.nan
    return features


def regime(f):
    """Rule-based regime with fixed definitions; first matching rule wins."""
    atr_day = f["atr_rel"].rolling(1440, min_periods=720).median()
    impulse = f["roc5"].abs() / (f["atr_rel"] * np.sqrt(5))
    conditions = [
        f["volume_z"] < -1.0,                                            # thin trading vs the last day
        f["atr_rel"] > 2 * atr_day,                                      # volatility at least twice the daily median
        impulse > 2.5,                                                   # 5-minute move above 2.5 typical sigmas
        (f["adx"] > 25) & (f["ema_gap_9_21"] > 0) & (f["structure"] > 0) & (f["roc5"] >= 0),
        (f["adx"] > 25) & (f["ema_gap_9_21"] < 0) & (f["structure"] < 0) & (f["roc5"] <= 0),
        (f["adx"] > 20) & (np.sign(f["ema_slope_21"]) * np.sign(f["roc5"]) < 0),  # counter-move inside a trend
        f["structure_change"].abs() >= 3,                                # HH/HL flipped to LH/LL or back
        (f["adx"] < 20) & (f["consolidation"] < 8),
    ]
    out = np.select([c.fillna(False).to_numpy(bool) for c in conditions], REGIMES[:-1], default="transition")
    return pd.Series(out, index=f.index).where(f["adx"].notna() & atr_day.notna())


def labels(okx, horizon):
    """1 = UP, 0 = DOWN, NaN = FLAT or unavailable; also returns the FLAT mask."""
    entry = okx["open"].shift(-1)
    exit_ = okx["open"].shift(-1 - horizon)
    y = pd.Series(np.where(exit_ > entry, 1., np.where(exit_ < entry, 0., np.nan)), index=okx.index)
    available = entry.notna() & exit_.notna()
    return y.where(available), (exit_ == entry) & available


def build(okx_frames, binance_frames=None):
    """Feature frames per symbol on a full minute grid."""
    features = {}
    for symbol, frame in okx_frames.items():
        g = grid(frame)
        b = grid(binance_frames[symbol], g.index[0], g.index[-1] + MINUTE) if binance_frames else None
        f = single(g, b)
        features[symbol] = f
    features = with_peers(features)
    for symbol, f in features.items():
        f["regime"] = regime(f)
    return features
