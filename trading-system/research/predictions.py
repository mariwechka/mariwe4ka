"""Continuous forecast-quality tracking.

Every signal (traded or not) is stored with its direction, the price at signal time and P(direction
right) per horizon. The probabilities are estimated ONLY from history before the forward test started,
so they are genuine out-of-sample forecasts. When a horizon has elapsed the realised move is filled in
from OKX 1-minute candles. Metrics: directional accuracy, Brier score, calibration, and the net return
after round-trip costs. Accuracy is not profitability: a 55 % hit rate with small wins and large
losses still loses money, so the net figure is reported next to it.
"""
from __future__ import annotations

import time

import numpy as np
import pandas as pd
from sqlalchemy import select

from core.types import TF_SECONDS
from database.models import Prediction
from research import stats
from research.data import load

HORIZONS = {"1m": 60, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "4h": 14400, "24h": 86400}


def _price_at(df: pd.DataFrame, tf: str, t_ms: np.ndarray) -> np.ndarray:
    """Close of the bar that ENDS exactly at t (nan if not available)."""
    if df.empty:
        return np.full(len(t_ms), np.nan)
    s = pd.Series(df["close"].to_numpy(float), index=df["ts"].to_numpy() + TF_SECONDS[tf] * 1000)
    return s.reindex(t_ms).to_numpy()


def entry_events(sig: np.ndarray) -> np.ndarray:
    """Bars where the target position changes to a non-zero direction (fresh signals)."""
    prev = np.concatenate([[0], sig[:-1]])
    return np.flatnonzero((sig != 0) & (sig != prev))


def prob_table(df: pd.DataFrame, tf: str, sig: np.ndarray, one_min: pd.DataFrame, before_ms: int) -> dict:
    """P(direction right) per horizon from historical signals that closed before `before_ms`.
    Laplace-smoothed; n kept so thin estimates are visible."""
    idx = entry_events(sig)
    t_sig = df["ts"].to_numpy()[idx] + TF_SECONDS[tf] * 1000
    keep = t_sig < before_ms
    idx, t_sig = idx[keep], t_sig[keep]
    d = sig[idx]
    p0 = df["close"].to_numpy(float)[idx]
    out = {}
    for h, sec in HORIZONS.items():
        src, stf = (df, tf) if sec % TF_SECONDS[tf] == 0 else (one_min, "1m")
        p1 = _price_at(src, stf, t_sig + sec * 1000)
        ok = np.isfinite(p1) & (t_sig + sec * 1000 < before_ms)
        right = (np.sign(p1[ok] - p0[ok]) == d[ok]).sum()
        n = int(ok.sum())
        out[h] = {"p": float((right + 1) / (n + 2)), "n": n}
    return out


async def record(db, *, source: str, symbol: str, direction: int, price: float, prob: dict, traded: bool, reason: str,
                 cost_rt: float, account_id: int | None = None, ts: int | None = None) -> None:
    async with db.session() as s, s.begin():
        s.add(Prediction(ts=ts or int(time.time() * 1000), source=source, account_id=account_id, symbol=symbol,
                         direction=int(direction), price=float(price), prob={h: v["p"] for h, v in prob.items()},
                         traded=traded, reason=reason[:500], cost_rt=cost_rt))


async def resolve(db, root: str, dl=None) -> int:
    """Fill realised moves for elapsed horizons. Downloads fresh 1m candles for symbols that need them."""
    now = int(time.time() * 1000)
    async with db.session() as s:
        rows = (await s.execute(select(Prediction).where(Prediction.resolved.is_(False)))).scalars().all()
    if not rows:
        return 0
    frames = {}
    for sym in {r.symbol for r in rows}:
        frames[sym] = await dl.update(sym, "1m") if dl else load(root, sym, "1m")
    n = 0
    async with db.session() as s, s.begin():
        for r in rows:
            real = dict(r.realized or {})
            for h, sec in HORIZONS.items():
                t = r.ts + sec * 1000
                if h in real or t > now - 120_000:
                    continue
                t_bar = (t // 60_000) * 60_000           # first 1m bar ending at or after t
                t_bar += 0 if t_bar == t else 60_000
                p = _price_at(frames[r.symbol], "1m", np.array([t_bar]))[0]
                if np.isfinite(p):
                    real[h] = float(p / r.price - 1)
                elif t < now - 3 * 86400_000:
                    real[h] = None                        # data gap: recorded as missing, never invented
            r.realized = real
            r.resolved = all(h in real for h in HORIZONS)
            n += 1
            s.add(r)
    return n


def summarize(rows: list[Prediction]) -> list[dict]:
    """Per (source, traded flag, horizon): accuracy, Brier, calibration, mean net return after costs."""
    out = []
    groups: dict[tuple, list] = {}
    for r in rows:
        groups.setdefault((r.source, r.traded), []).append(r)
    for (src, traded), rs in sorted(groups.items()):
        for h in HORIZONS:
            pts = [(r.direction * r.realized[h], r.prob.get(h, 0.5), r.cost_rt) for r in rs
                   if r.realized.get(h) is not None]
            if not pts:
                continue
            ret = np.array([p[0] for p in pts])
            prob = np.array([p[1] for p in pts])
            y = (ret > 0).astype(float)
            net = ret - np.array([p[2] for p in pts])
            bins = []
            for lo in np.arange(0, 1, 0.1):
                m = (prob >= lo) & (prob < lo + 0.1)
                if m.any():
                    bins.append({"p_lo": round(float(lo), 1), "n": int(m.sum()), "mean_p": float(prob[m].mean()), "hit": float(y[m].mean())})
            ci = stats.bootstrap_mean(net, n=2000)
            out.append({"source": src, "traded": traded, "horizon": h, "n": len(pts), "accuracy": float(y.mean()),
                        "brier": float(((prob - y) ** 2).mean()), "brier_coinflip": 0.25, "calibration": bins,
                        "mean_gross": float(ret.mean()), "mean_net": float(net.mean()), "net_ci": [ci["lo"], ci["hi"]]})
    return out


async def metrics(db) -> list[dict]:
    async with db.session() as s:
        rows = (await s.execute(select(Prediction))).scalars().all()
    return summarize(rows)
