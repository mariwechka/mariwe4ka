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


async def study(db, ahead: int = 5) -> dict:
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
        fwd = (mid.shift(-ahead) / mid - 1).to_numpy()
        imb = g["imbalance"].to_numpy()
        ok = np.isfinite(fwd)
        ic = spearmanr(imb[ok], fwd[ok]).statistic
        cost = 2 * costs_for(sym).per_side()
        thr = np.quantile(np.abs(imb[ok]), 0.8)
        sel = ok & (np.abs(imb) > thr)
        idx = np.flatnonzero(sel)[::ahead]  # non-overlapping
        rets = np.sign(imb[idx]) * fwd[idx] - cost
        b = bootstrap_mean(rets)
        out[sym] = {**liq, "ic": float(ic), "trades": int(len(rets)), "mean_net": b["mean"], "ci_lo": b["lo"], "ci_hi": b["hi"],
                    "verdict": "edge after costs" if b["lo"] > 0 and len(rets) >= 100 else "no edge after costs"}
    return {"symbols": out, "ahead_snapshots": ahead, "min_samples": MIN_SAMPLES}
