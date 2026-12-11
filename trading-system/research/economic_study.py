"""Frozen Stage 29 economic forecasting and long-horizon portfolio evaluation."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd

from research.economic_costs import HORIZONS, threshold
from research.economic_data import CONTROL, DEVELOPMENT, DEV_END, DEV_START, HOUR, REFERENCE, TEST_END, TEST_START, data_file
from research.economic_execution import DAY, simulate
from research.experimental_replay import instrument_snapshot
from research.stats import holm
from risk_management.engine import RiskLimits

GATE_BPS = threshold(RiskLimits())["total_bps"]
RULES = ("momentum", "relative", "rotation", "consolidation", "breakout", "reversion", "regime", "intermarket")


def dense(frame):
    source = frame.sort_values("ts").set_index("ts")
    return source.reindex(range(int(source.index.min()), int(source.index.max()) + 1, HOUR))


def conditions(bars, btc):
    c = bars.close
    view = pd.DataFrame(index=bars.index)
    for h in (1, 4, 24, 48, 72, 168):
        view[f"r{h}"] = c.pct_change(h, fill_method=None).where(c.notna().rolling(h + 1).sum() == h + 1)
    b24 = btc.close.pct_change(24, fill_method=None)
    b72 = btc.close.pct_change(72, fill_method=None)
    view["momentum"] = view.r72.gt(.02) & view.r24.gt(0)
    view["relative"] = (view.r72 - b72).gt(.02) & view.r72.gt(0)
    hi12 = bars.high.shift().rolling(12).max()
    lo12 = bars.low.shift().rolling(12).min()
    wide = bars.high.shift().rolling(48).max() - bars.low.shift().rolling(48).min()
    view["consolidation"] = view.r72.gt(0) & (hi12 - lo12).le(.65 * wide) & c.gt(hi12)
    view["breakout"] = c.gt(bars.high.shift().rolling(72).max())
    view["reversion"] = c.lt(c.rolling(72).mean() - 2 * c.rolling(72).std()) & view.r168.gt(-.05)
    vol = view.r1
    view["regime"] = view.r48.gt(0) & b72.gt(0) & vol.rolling(24).std().le(vol.rolling(168).std())
    view["intermarket"] = b24.gt(.01) & view.r48.gt(.005) & view.r4.gt(0)
    prev = c.shift()
    tr = np.maximum(bars.high - bars.low, np.maximum((bars.high - prev).abs(), (bars.low - prev).abs()))
    view["atr"] = tr.rolling(14).mean() / c
    view["turnover"] = bars.quote_volume.rolling(24).sum()
    view["range_24h"] = (bars.high.rolling(24).max() - bars.low.rolling(24).min()) / c
    ema_short = c.ewm(span=24, adjust=False, min_periods=24).mean()
    ema_long = c.ewm(span=72, adjust=False, min_periods=72).mean()
    view["trend"] = ema_short.gt(ema_long) & ema_short.shift().le(ema_long.shift())
    view["decision_ms"] = view.index + HOUR
    return view.loc[view.r168.notna()]


def panel(markets, frames, features, horizon, begin, end):
    pieces = []
    for symbol in markets:
        bars = frames[symbol]
        q = features[symbol].copy()
        q["entry_ms"] = q.decision_ms + HOUR
        q["due_ms"] = q.entry_ms + horizon * HOUR
        entry = bars.open.shift(-2)
        exit_close = bars.close.shift(-horizon - 1)
        have_data = bars[["open", "high", "low", "close", "volume"]].notna().all(axis=1)
        complete = have_data.rolling(horizon).sum().shift(-horizon - 1).eq(horizon)
        q["gross_bps"] = ((exit_close / entry - 1) * 10_000).where(complete)
        q["mae_bps"] = ((bars.low.rolling(horizon).min().shift(-horizon - 1) / entry - 1) * 10_000).where(complete)
        q["symbol"] = symbol
        pieces.append(q.loc[q.decision_ms.ge(begin) & q.due_ms.le(end) & q.decision_ms.mod(horizon * HOUR).eq(0)])
    merged = pd.concat(pieces, ignore_index=True)
    leaders = merged.sort_values(["r168", "symbol"], ascending=[False, True]).drop_duplicates("decision_ms")
    merged["rotation"] = merged.index.isin(leaders.index) & merged.r168.gt(.01)
    return merged


def day_blocks(values, timestamps, begin, end, seed=29):
    """Synchronous circular 14-day blocks; same dates resampled across markets."""
    values = np.asarray(values, float)
    timestamps = np.asarray(timestamps, dtype=np.int64)
    if not len(values):
        return {"mean": None, "lo": None, "hi": None, "p_one_sided": 1.0}
    n_days = (end - begin) // DAY
    ix = np.clip((timestamps - begin) // DAY, 0, n_days - 1)
    daily_sum = np.bincount(ix, weights=values, minlength=n_days)
    daily_n = np.bincount(ix, minlength=n_days)
    block = min(14, n_days)
    rng = np.random.default_rng(seed)
    starts = rng.integers(0, n_days, size=(2500, (n_days + block - 1) // block))
    drawn = ((starts[:, :, None] + np.arange(block)) % n_days).reshape(2500, -1)[:, :n_days]
    counts = daily_n[drawn].sum(axis=1)
    valid = counts > 0
    draws = daily_sum[drawn].sum(axis=1)[valid] / counts[valid]
    avg = float(values.mean())
    if valid.sum() < 100:
        return {"mean": avg, "lo": None, "hi": None, "p_one_sided": 1.0}
    return {"mean": avg, "lo": float(np.quantile(draws, .025)), "hi": float(np.quantile(draws, .975)),
            "p_one_sided": float((1 + ((draws - avg) >= avg).sum()) / (1 + len(draws)))}


def training_estimate(rows):
    paths = rows.dropna(subset=["gross_bps", "mae_bps"])
    if len(paths) < 30:
        return {"n": len(paths), "usable": False, "reason": "fewer than 30 development signals"}
    edge = day_blocks(paths.gross_bps - GATE_BPS, paths.decision_ms, DEV_START, DEV_END)
    hit = paths.gross_bps.gt(GATE_BPS).astype(float)
    prob = day_blocks(hit, paths.decision_ms, DEV_START, DEV_END)
    distribution = {f"p{int(q*100)}": float(paths.gross_bps.quantile(q)) for q in (.1, .5, .9)}
    return {"n": len(paths), "usable": True, "p_exceeds_gate": float(hit.mean()), "p_interval": [prob["lo"], prob["hi"]],
            "expected_net_bps": edge["mean"], "net_interval_bps": [edge["lo"], edge["hi"]],
            "gross_bps": distribution, "possible_mae_p10_bps": float(paths.mae_bps.quantile(.1)),
            "allows_experimental_entry": bool(edge["mean"] > 0 and edge["lo"] is not None and edge["lo"] > 0)}


def out_of_sample(rows, prediction, baseline):
    paths = rows.dropna(subset=["gross_bps", "mae_bps"])
    if not len(paths):
        return {"n": 0}
    outcome = paths.gross_bps.gt(GATE_BPS).astype(float)
    evaluation = {"n": len(paths), "observed_rate": float(outcome.mean()),
                  "net_bps_interval": day_blocks(paths.gross_bps - GATE_BPS, paths.decision_ms, TEST_START, TEST_END)}
    if prediction["usable"] and baseline["usable"]:
        p, ref = prediction["p_exceeds_gate"], baseline["p_exceeds_gate"]
        errors, baseline_errors = (p - outcome) ** 2, (ref - outcome) ** 2
        evaluation.update(brier=float(errors.mean()), baseline_brier=float(baseline_errors.mean()),
                          calibration_gap=float(p - outcome.mean()), unconditional_probability=ref,
                          brier_improvement=day_blocks(baseline_errors - errors, paths.decision_ms, TEST_START, TEST_END))
    return evaluation


def signals(rows):
    cols = ["symbol", "decision_ms", "entry_ms", "due_ms", "atr", "turnover", "range_24h", "r168"]
    return rows[cols].dropna().rename(columns={"r168": "rank"}).to_dict("records")


def portfolio(rows, frames, markets, slip):
    performance, daily = simulate(signals(rows), frames, markets, TEST_START, TEST_END, slip)
    days = TEST_START + np.arange(len(daily)) * DAY
    performance["daily_pnl_fraction"] = day_blocks(daily, days, TEST_START, TEST_END)
    return performance


def random_controls(rows, reference, frames, markets):
    replicates = []
    for seed in range(29, 37):
        parts = []
        for symbol in CONTROL:
            pool = rows.loc[rows.symbol.eq(symbol)]
            count = int(reference.symbol.eq(symbol).sum())
            parts.append(pool.sample(n=count, random_state=seed))
        replicates.append(portfolio(pd.concat(parts), frames, markets, 5))
    return {"seeds": list(range(29, 37)), "replicates": replicates,
            "median_net": float(np.median([m["net"] for m in replicates])),
            "min_net": min(m["net"] for m in replicates), "max_net": max(m["net"] for m in replicates),
            "median_closed": float(np.median([m["closed"] for m in replicates]))}


def run(root, output):
    symbols = (*DEVELOPMENT, *CONTROL, REFERENCE)
    files = {s: data_file(root, s) for s in symbols}
    frames = {s: dense(pd.read_parquet(p)) for s, p in files.items()}
    features = {s: conditions(frames[s], frames[REFERENCE]) for s in (*DEVELOPMENT, *CONTROL)}
    instruments = asyncio.run(instrument_snapshot({(s, "spot") for s in CONTROL}))
    markets = {s: instruments[s, "spot"] for s in CONTROL}
    result = {"protocol": "stage29_v1", "economic_gate_bps": GATE_BPS,
              "window_ms": {"development": [DEV_START, DEV_END], "control": [TEST_START, TEST_END]},
              "data": {s: {"bars": len(frames[s]), "missing_closes": int(frames[s].close.isna().sum()),
                           "sha256": hashlib.sha256(files[s].read_bytes()).hexdigest()} for s in symbols},
              "horizons": {}, "hold_usdt": {"balance": 10, "closed": 0, "net": 0, "drawdown": 0}}
    hold = panel(CONTROL, frames, features, 1, TEST_START, TEST_END)
    first_entries = hold.groupby("symbol", sort=False).head(1).assign(due_ms=TEST_END)
    # Preserve the preregistered ADA comparator. Report every other control
    # market as a supplemental first-entry sensitivity, with no asset selection.
    result["buy_hold_with_protection"] = portfolio(first_entries.loc[first_entries.symbol.eq("ADA/USDT")], frames, markets, 5)
    result["supplemental_buy_hold_by_market"] = {
        symbol: portfolio(first_entries.loc[first_entries.symbol.eq(symbol)], frames, markets, 5)
        for symbol in CONTROL if symbol != "ADA/USDT"
    }
    entries, forecasts = [], []
    for h in HORIZONS:
        dev = panel(DEVELOPMENT, frames, features, h, DEV_START, DEV_END)
        test = panel(CONTROL, frames, features, h, TEST_START, TEST_END)
        baseline = training_estimate(dev)
        profiles = {}
        for name in RULES:
            selected = test.loc[test[name]]
            model = training_estimate(dev.loc[dev[name]])
            verification = out_of_sample(selected, model, baseline)
            standard = portfolio(selected, frames, markets, 5)
            stress = portfolio(selected, frames, markets, 20)
            gated = portfolio(selected if model.get("allows_experimental_entry") else selected.iloc[:0], frames, markets, 5)
            row = {"control_signals": len(selected), "estimate": model, "verification": verification, "standard": standard,
                   "stress": stress, "economic_gate": gated}
            profiles[name] = row
            entries.append((row, standard["daily_pnl_fraction"]["p_one_sided"] if standard["closed"] else 1.0))
            forecasts.append((verification, verification.get("brier_improvement", {}).get("p_one_sided", 1.0)))
        result["horizons"][str(h)] = {"hypotheses": profiles,
            "ema_24_72": portfolio(test.loc[test.trend], frames, markets, 5),
            "random_momentum_frequency": random_controls(test, test.loc[test.momentum], frames, markets)}
        print(h, {name: (r["standard"]["closed"], round(r["standard"]["net"], 4)) for name, r in profiles.items()}, flush=True)
    for (row, _), passes in zip(entries, holm([p for _, p in entries])):
        row["net_passes_holm"] = bool(passes)
    for (row, _), passes in zip(forecasts, holm([p for _, p in forecasts])):
        row["brier_passes_holm"] = bool(passes)
    output.write_text(json.dumps(result, indent=2, allow_nan=False) + chr(10), encoding="utf8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    run(args.data, args.output)
