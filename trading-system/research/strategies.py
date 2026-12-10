"""Parametric, vectorised research strategies.

Every strategy maps (features, params) -> target position per bar (+1/0/-1, decided on the bar close)
plus per-bar stop and target distances in price units. All inputs are causal (rolling windows
ending at t, prior-bar channels shifted by one). Search spaces are deliberately small: fewer
knobs = fewer ways to fit noise.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

import numpy as np
import pandas as pd
from numba import njit

from indicators import ta
from research.regime import classify


class Features:
    """Per-dataset indicator cache so optimisation trials do not recompute the same series."""

    def __init__(self, df: pd.DataFrame, tf: str):
        self.df = df.reset_index(drop=True)
        self.tf = tf
        self._c: dict = {}

    def get(self, key, fn):
        if key not in self._c:
            self._c[key] = fn()
        return self._c[key]

    @property
    def close(self) -> pd.Series:
        return self.df["close"]

    def ema(self, n): return self.get(("ema", n), lambda: ta.ema(self.close, n))
    def sma(self, n): return self.get(("sma", n), lambda: ta.sma(self.close, n))
    def std(self, n): return self.get(("std", n), lambda: self.close.rolling(n).std())
    def rsi(self, n): return self.get(("rsi", n), lambda: ta.rsi(self.close, n))
    def atr(self, n=14): return self.get(("atr", n), lambda: ta.atr(self.df, n))
    def adx(self): return self.get(("adx",), lambda: ta.adx(self.df, 14)["adx"])
    def hh(self, n): return self.get(("hh", n), lambda: self.df["high"].rolling(n).max().shift(1))
    def ll(self, n): return self.get(("ll", n), lambda: self.df["low"].rolling(n).min().shift(1))
    def roc(self, n): return self.get(("roc", n), lambda: self.close.pct_change(n))
    def vol(self, n=50): return self.get(("vol", n), lambda: self.close.pct_change().rolling(n).std())
    def regime(self): return self.get(("regime",), lambda: classify(self.df))

    def vol_z(self, n=50):
        def f():
            lv = np.log1p(self.df["volume"])
            return (lv - lv.rolling(n).mean().shift(1)) / lv.rolling(n).std().shift(1)
        return self.get(("vol_z", n), f)

    def clv(self):
        def f():
            d = self.df
            rng = (d["high"] - d["low"]).replace(0, np.nan)
            return (((d["close"] - d["low"]) - (d["high"] - d["close"])) / rng).fillna(0)
        return self.get(("clv",), f)

    def rvwap(self, n):
        def f():
            d = self.df
            tp = (d["high"] + d["low"] + d["close"]) / 3
            return (tp * d["volume"]).rolling(n).sum() / d["volume"].rolling(n).sum()
        return self.get(("rvwap", n), f)

    def ref_close(self) -> pd.Series:
        """Close of the reference market (BTC) on the same bar grid; present only for cross-market hypotheses."""
        return self.df["ref_close"]

    def htf_trend(self, mult, n):
        """Sign of the EMA(n) slope on a timeframe `mult` times larger, using COMPLETED higher bars only."""
        def f():
            c = self.close
            grp = np.arange(len(c)) // mult
            hc = c.groupby(grp).last()
            complete = pd.Series(np.bincount(grp) == mult, index=hc.index)
            e = ta.ema(hc.where(complete).ffill(), n)
            tr = np.sign(e - e.shift(1)).where(complete)
            # higher bar k is known only after its last lower bar closes -> available from group k+1 on
            return pd.Series(tr.shift(1).reindex(grp).to_numpy(), index=c.index).ffill().fillna(0)
        return self.get(("htf", mult, n), f)


@njit(cache=True)
def _latch(le, se, lx, sx):
    n = len(le)
    out = np.zeros(n, np.int64)
    pos = 0
    for i in range(n):
        if pos == 1 and lx[i]:
            pos = 0
        elif pos == -1 and sx[i]:
            pos = 0
        if pos == 0:
            if le[i]:
                pos = 1
            elif se[i]:
                pos = -1
        out[i] = pos
    return out


@njit(cache=True)
def _hold(le, se, hold):
    """Event-driven: enter on an event, stay `hold` bars (a fresh event in the same direction extends it)."""
    n = len(le)
    out = np.zeros(n, np.int64)
    pos = 0
    left = 0
    for i in range(n):
        if le[i]:
            pos, left = 1, hold
        elif se[i]:
            pos, left = -1, hold
        elif left > 0:
            left -= 1
            if left == 0:
                pos = 0
        out[i] = pos
    return out


def _b(s) -> np.ndarray:
    return np.asarray(pd.Series(s).fillna(False).to_numpy(), dtype=np.bool_)


def latch(le, se, lx, sx, side: str) -> np.ndarray:
    se = se if side == "both" else pd.Series(False, index=pd.Series(le).index)
    return _latch(_b(le), _b(se), _b(lx), _b(sx))


@dataclass
class Spec:
    name: str
    space: dict            # param -> ("int"|"float", lo, hi) or ("cat", [choices])
    fn: Callable           # (Features, params) -> np.ndarray target position
    max_hold: str | None = None   # param name holding a bar limit
    note: str = ""


COMMON = {"stop_atr": ("float", 0.75, 4.0), "tp_atr": ("float", 0.0, 8.0), "side": ("cat", ["long", "both"])}


def levels(F: Features, p: dict) -> tuple[np.ndarray, np.ndarray]:
    a = F.atr(14).to_numpy()
    stop = a * p["stop_atr"]
    tp = a * p["tp_atr"] if p.get("tp_atr", 0) >= 0.5 else np.full(len(a), np.nan)
    return stop, tp


def trend(F, p):
    f, s = F.ema(p["fast"]), F.ema(p["fast"] * p["slow_mult"])
    strong = F.adx() >= p["adx_min"]
    return latch((f > s) & strong, (f < s) & strong, f < s, f > s, p["side"])


def mean_reversion(F, p):
    m, sd, r = F.sma(p["n"]), F.std(p["n"]), F.rsi(p["rsi_n"])
    c = F.close
    return latch((c < m - p["k"] * sd) & (r < p["rsi_lo"]), (c > m + p["k"] * sd) & (r > 100 - p["rsi_lo"]),
                 c >= m, c <= m, p["side"])


def momentum(F, p):
    z = F.roc(p["n"]) / (F.vol(100) * np.sqrt(p["n"]))
    t = F.close > F.ema(p["trend_n"])
    return latch((z > p["z"]) & t, (z < -p["z"]) & ~t, z < 0, z > 0, p["side"])


def breakout(F, p):
    c = F.close
    vz = F.vol_z() >= p["vol_z"]
    return latch((c > F.hh(p["n"])) & vz, (c < F.ll(p["n"])) & vz, c < F.ll(p["exit_n"]), c > F.hh(p["exit_n"]), p["side"])


def pullback(F, p):
    c, f, s, r = F.close, F.ema(p["fast"]), F.ema(p["slow"]), F.rsi(p["rsi_n"])
    up, dn = (c > s) & (f > s), (c < s) & (f < s)
    return latch(up & (r < p["rsi_lo"]), dn & (r > 100 - p["rsi_lo"]), (r > p["rsi_exit"]) | ~up, (r < 100 - p["rsi_exit"]) | ~dn, p["side"])


def volume_imbalance(F, p):
    # OKX candles carry no taker-side volume: close-location value x volume is the signed-flow proxy
    d = F.df
    flow = (F.clv() * d["volume"]).rolling(p["n"]).sum() / d["volume"].rolling(p["n"]).sum()
    return latch(flow > p["thr"], flow < -p["thr"], flow < 0, flow > 0, p["side"])


def vol_breakout(F, p):
    d, a = F.df, F.atr(14).shift(1)
    up = d["close"] > d["open"] + p["k"] * a
    dn = d["close"] < d["open"] - p["k"] * a
    return _hold(_b(up), _b(dn) if p["side"] == "both" else np.zeros(len(d), np.bool_), int(p["hold"]))


def vwap_reversion(F, p):
    c, v, a = F.close, F.rvwap(p["n"]), F.atr(14)
    z = (c - v) / a
    return latch(z < -p["k"], z > p["k"], z >= 0, z <= 0, p["side"])


def liquidity(F, p):
    # liquidity shock: abnormal volume with a strong close in its direction
    vz, clv = F.vol_z(), F.clv()
    dn = (vz > p["vz"]) & (clv < -p["clv"])
    return _hold(_b((vz > p["vz"]) & (clv > p["clv"])), _b(dn) if p["side"] == "both" else np.zeros(len(vz), np.bool_), int(p["hold"]))


def mtf(F, p):
    base = breakout(F, {"n": p["n"], "exit_n": p["exit_n"], "vol_z": -99, "side": p["side"]})
    htf = F.htf_trend(p["mult"], p["htf_n"]).to_numpy()
    out = base.copy()
    out[(base == 1) & (htf <= 0)] = 0
    out[(base == -1) & (htf >= 0)] = 0
    return out


def regime_switch(F, p):
    reg = F.regime().to_numpy()
    tr = trend(F, {"fast": p["fast"], "slow_mult": 4, "adx_min": 0, "side": p["side"]})
    mr = mean_reversion(F, {"n": p["n"], "k": p["k"], "rsi_n": 14, "rsi_lo": 35, "side": p["side"]})
    out = np.zeros(len(reg), np.int64)
    trending = (reg == "trend_up") | (reg == "trend_down")
    ranging = (reg == "range") | (reg == "low_volatility")
    out[trending] = tr[trending]
    out[ranging] = mr[ranging]
    return out  # flat in high volatility, illiquid, anomaly, unknown


# --- stage 19 hypotheses: cross-market, volatility regime change, time-of-day ---------------------------

def lead_lag(F, p):
    """BTC moves first, the alt has not followed yet: trade the alt in BTC's direction for `hold` bars."""
    n = p["n"]
    btc = F.get(("ref_roc", n), lambda: F.ref_close().pct_change(n))
    bvol = F.get(("ref_vol",), lambda: F.ref_close().pct_change().rolling(100).std())
    z = btc / (bvol * np.sqrt(n))
    alt = F.roc(n)
    up = (z > p["z"]) & (alt < btc * p["lag"])
    dn = (z < -p["z"]) & (alt > btc * p["lag"])
    return _hold(_b(up), _b(dn) if p["side"] == "both" else np.zeros(len(z), np.bool_), int(p["hold"]))


def residual_reversion(F, p):
    """Alt's return not explained by BTC (rolling beta, past data only) mean-reverts."""
    def resid():
        a = np.log(F.close).diff()
        b = np.log(F.ref_close()).diff()
        beta = (a.rolling(200).cov(b) / b.rolling(200).var()).shift(1)
        return a - beta * b
    r = F.get(("resid",), resid)
    n = p["n"]
    cum = r.rolling(n).sum()
    z = cum / (r.rolling(200).std().shift(1) * np.sqrt(n))
    return latch(z < -p["k"], z > p["k"], z >= 0, z <= 0, p["side"])


def vol_squeeze(F, p):
    """Volatility compression (bandwidth in its lowest quantile) followed by a range break."""
    n = p["n"]
    bw = F.std(n) / F.sma(n)
    rank = F.get(("bw_rank", n), lambda: bw.rolling(500, min_periods=200).rank(pct=True).shift(1))
    squeezed = rank < p["q"]
    c = F.close
    up = squeezed & (c > F.hh(n))
    dn = squeezed & (c < F.ll(n))
    return _hold(_b(up), _b(dn) if p["side"] == "both" else np.zeros(len(c), np.bool_), int(p["hold"]))


def session(F, p):
    """Time-of-day seasonality: hold `dir` during a UTC window [start, start+length) chosen on development data."""
    hour = F.get(("hour",), lambda: pd.Series(pd.to_datetime(F.df["ts"] + F.df["ts"].diff().median(), unit="ms", utc=True).dt.hour))
    inside = ((hour - p["start"]) % 24) < p["length"]
    d = int(p["dir"])
    if d < 0 and p["side"] != "both":
        return np.zeros(len(hour), np.int64)
    return np.where(inside.to_numpy(), d, 0).astype(np.int64)


NEEDS_REF = {"lead_lag", "residual_reversion"}   # need BTC on the same grid; not run on BTC itself
STAGE19 = {"lead_lag", "residual_reversion", "vol_squeeze", "session"}


SPECS: dict[str, Spec] = {s.name: s for s in [
    Spec("trend_following", {"fast": ("int", 5, 60), "slow_mult": ("int", 2, 6), "adx_min": ("float", 0, 35)}, trend),
    Spec("mean_reversion", {"n": ("int", 10, 100), "k": ("float", 1.0, 3.0), "rsi_n": ("int", 2, 21), "rsi_lo": ("float", 10, 40)}, mean_reversion),
    Spec("momentum", {"n": ("int", 3, 100), "z": ("float", 0.5, 3.0), "trend_n": ("int", 20, 300)}, momentum),
    Spec("breakout", {"n": ("int", 10, 200), "exit_n": ("int", 5, 100), "vol_z": ("float", -1.0, 2.5)}, breakout),
    Spec("pullback", {"fast": ("int", 10, 50), "slow": ("int", 60, 300), "rsi_n": ("int", 2, 14), "rsi_lo": ("float", 10, 40),
                      "rsi_exit": ("float", 50, 80)}, pullback),
    Spec("volume_imbalance", {"n": ("int", 5, 100), "thr": ("float", 0.05, 0.6)}, volume_imbalance,
         note="taker-side volume unavailable in OKX candles; CLV x volume proxy"),
    Spec("volatility_breakout", {"k": ("float", 0.5, 3.0), "hold": ("int", 1, 48)}, vol_breakout),
    Spec("vwap_reversion", {"n": ("int", 20, 500), "k": ("float", 0.5, 4.0)}, vwap_reversion),
    Spec("liquidity_shock", {"vz": ("float", 1.0, 4.0), "clv": ("float", 0.2, 0.9), "hold": ("int", 1, 48)}, liquidity),
    Spec("multi_timeframe", {"n": ("int", 10, 200), "exit_n": ("int", 5, 100), "mult": ("cat", [4, 8, 16]), "htf_n": ("int", 10, 100)}, mtf),
    Spec("regime_switching", {"fast": ("int", 5, 60), "n": ("int", 10, 100), "k": ("float", 1.0, 3.0)}, regime_switch),
    Spec("lead_lag", {"n": ("int", 1, 12), "z": ("float", 1.0, 4.0), "lag": ("float", 0.0, 0.8), "hold": ("int", 1, 24)}, lead_lag,
         note="BTC as leader; BTC candles merged on the same bar grid"),
    Spec("residual_reversion", {"n": ("int", 3, 100), "k": ("float", 1.0, 3.5)}, residual_reversion,
         note="alt return net of rolling BTC beta"),
    Spec("vol_squeeze", {"n": ("int", 10, 100), "q": ("float", 0.02, 0.3), "hold": ("int", 1, 48)}, vol_squeeze),
    Spec("session", {"start": ("int", 0, 23), "length": ("int", 1, 12), "dir": ("cat", [1, -1])}, session,
         note="hour of the bar close, UTC"),
]}


def with_ref(df: pd.DataFrame, ref: pd.DataFrame) -> pd.DataFrame:
    """Inner-join the reference close on bar open time (both series are OKX bars on the same grid)."""
    return df.merge(ref[["ts", "close"]].rename(columns={"close": "ref_close"}), on="ts", how="inner").reset_index(drop=True)


def run_spec(spec: Spec, F: Features, p: dict) -> tuple[np.ndarray, np.ndarray, np.ndarray, int]:
    sig = spec.fn(F, p)
    stop, tp = levels(F, p)
    return sig, stop, tp, int(p[spec.max_hold]) if spec.max_hold else 0


def last_signal(name: str, params: dict, df: pd.DataFrame, tf: str) -> tuple[int, float, float]:
    """Live use: target position on the last closed bar and stop/target distances."""
    F = Features(df, tf)
    sig, stop, tp, _ = run_spec(SPECS[name], F, params)
    return int(sig[-1]), float(stop[-1]), float(tp[-1])
