"""Order-book study on snapshots the worker records (OKX offers no historical order books through its API,
so this hypothesis can only be tested forward, on data collected by this system).

Question: does top-of-book depth imbalance predict the mid-price move over the next few snapshots
by more than the round-trip cost? Also reports the measured spread/depth used as liquidity reality check.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
from scipy.stats import spearmanr
from sqlalchemy import select

from database.models import SnapshotRow
from research.engine import costs_for
from research.stats import bootstrap_mean

MIN_SAMPLES = 2000


async def study(db, horizon_s: float = 60.0) -> dict:
    async with db.session() as s:
        rows = (await s.execute(select(SnapshotRow.symbol, SnapshotRow.ts, SnapshotRow.bid, SnapshotRow.ask,
                                       SnapshotRow.imbalance, SnapshotRow.spread_bps, SnapshotRow.bid_depth,
                                       SnapshotRow.ask_depth))).all()
    df = pd.DataFrame(rows, columns=["symbol", "ts", "bid", "ask", "imbalance", "spread_bps", "bid_depth", "ask_depth"])
    out = {}
    for sym, g in df.groupby("symbol"):
        g = g.sort_values("ts")
        mid = (g["bid"] + g["ask"]) / 2
        liq = {"samples": int(len(g)), "spread_bps_median": float(g["spread_bps"].median()),
               "spread_bps_p95": float(g["spread_bps"].quantile(0.95)),
               "depth_1pct_median_quote": float(((g["bid_depth"] + g["ask_depth"]) / 2 * mid).median())}
        if len(g) < MIN_SAMPLES:
            out[sym] = {**liq, "verdict": f"insufficient data: {len(g)} snapshots < {MIN_SAMPLES} (keeps collecting)"}
            continue
        ts = g["ts"].to_numpy()
        j = np.searchsorted(ts, ts + horizon_s * 1000)
        m = mid.to_numpy()
        fwd = np.full(len(m), np.nan)
        inside = j < len(m)
        fwd[inside] = m[j[inside]] / m[inside] - 1
        fwd[inside & ((ts[np.minimum(j, len(m) - 1)] - ts) > horizon_s * 1000 * 1.5)] = np.nan   # gap in recording
        imb = g["imbalance"].to_numpy()
        ok = np.isfinite(fwd)
        ic = spearmanr(imb[ok], fwd[ok]).statistic
        cost = 2 * costs_for(sym).per_side()
        thr = np.quantile(np.abs(imb[ok]), 0.8)
        sel = ok & (np.abs(imb) > thr)
        idx, last = [], -np.inf
        for k in np.flatnonzero(sel):           # non-overlapping holding periods
            if ts[k] >= last + horizon_s * 1000:
                idx.append(k)
                last = ts[k]
        idx = np.array(idx, dtype=int)
        rets = np.sign(imb[idx]) * fwd[idx] - cost
        b = bootstrap_mean(rets)
        gross = np.sign(imb[idx]) * fwd[idx]
        out[sym] = {**liq, "ic": float(ic), "mean_gross": float(gross.mean()) if len(gross) else 0.0, "round_trip_cost": cost, "trades": int(len(rets)), "mean_net": b["mean"], "ci_lo": b["lo"], "ci_hi": b["hi"],
                    "verdict": "edge after costs" if b["lo"] > 0 and len(rets) >= 100 else
                    f"no edge after costs (gross {gross.mean() * 1e4:+.2f} bps vs cost {cost * 1e4:.1f} bps per round trip)"}
    return {"symbols": out, "horizon_s": horizon_s, "min_samples": MIN_SAMPLES}
