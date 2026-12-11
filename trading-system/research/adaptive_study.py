"""Frozen stage 28 cross-market transfer study. Offline, disjoint time and holdout assets."""
from __future__ import annotations

import argparse
import asyncio
import csv
import gzip
import hashlib
import io
import json
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from research.adaptive_data import CONTROL, DEVELOPMENT, MINUTE_MS, file_for, ms
from research.adaptive_execution import MAKER_SCENARIOS, TAKER_COST, simulate
from research.direction10m_calibration import fit_temperature, scale
from research.experimental_replay import instrument_snapshot
from research.stats import holm

HORIZONS = (1, 5, 15, 30, 60, 240, 1440)
FLAT = 0.001
DAY_MS = 1440 * MINUTE_MS
FIT_START = ms("2026-10-27")
CAL_START = ms("2026-11-17")
FIT_END = ms("2026-11-26")
CONTROL_START = ms("2026-11-27")
CONTROL_END = ms("2026-12-10")
MOMENTUM = ("r15",)
TREND = tuple(f"r{h}" for h in HORIZONS) + ("relative60", "relative240", "btc60", "btc240")
FULL = TREND + ("volume_change", "volatility_change", "quoted_turnover", "price_impact_proxy", "trend_strength", "range_24h")
MODELS = {"prior": (), "momentum": MOMENTUM, "multiscale": TREND, "liquidity_linear": FULL, "liquidity_boost": FULL}


def dense(frame: pd.DataFrame) -> pd.DataFrame:
    frame = frame.set_index("ts").sort_index()
    return frame.reindex(range(int(frame.index[0]), int(frame.index[-1]) + 1, MINUTE_MS))


def features(bars: pd.DataFrame, btc: pd.DataFrame) -> pd.DataFrame:
    close = bars.close
    out = pd.DataFrame(index=bars.index)
    present = close.notna()
    for h in HORIZONS:
        out[f"r{h}"] = close.pct_change(h, fill_method=None).where(present.rolling(h + 1).sum() == h + 1)
    for h in (60, 240):
        ref = btc.close
        out[f"btc{h}"] = ref.pct_change(h, fill_method=None).where(ref.notna().rolling(h + 1).sum() == h + 1)
        out[f"relative{h}"] = out[f"r{h}"] - out[f"btc{h}"]
    log_vol = np.log1p(bars.quote_volume.rolling(60).sum())
    out["volume_change"] = log_vol.diff(60)
    short_vol = out.r1.rolling(60).std()
    out["volatility_change"] = short_vol / out.r1.rolling(240).std().replace(0, np.nan) - 1
    out["turnover"] = bars.quote_volume.rolling(1440).sum()
    out["quoted_turnover"] = np.log1p(out.turnover)
    out["price_impact_proxy"] = (out.r1.abs() / (1 + bars.quote_volume)).rolling(60).mean() * 1e6
    out["trend_strength"] = out.r60 / (short_vol * np.sqrt(60)).replace(0, np.nan)
    out["range_24h"] = (bars.high.rolling(1440).max() - bars.low.rolling(1440).min()) / close
    prev = close.shift(1)
    tr = np.maximum(bars.high - bars.low, np.maximum((bars.high - prev).abs(), (bars.low - prev).abs()))
    out["atr"] = tr.rolling(15).mean() / close
    out["regime"] = np.select([out.trend_strength > 1, out.trend_strength < -1], ["trend_up", "trend_down"], default="range")
    return out


def samples(bars, prepared, symbol, horizon):
    """Features end before entry; future gaps invalidate the outcome exactly at that horizon."""
    out = prepared.copy()
    out["decision_ms"] = out.index + MINUTE_MS
    out["entry_ms"] = out.decision_ms + MINUTE_MS
    out["due_ms"] = out.entry_ms + horizon * MINUTE_MS
    complete = bars[["open", "high", "low", "close", "volume"]].notna().all(axis=1)
    future = complete.rolling(horizon).sum().shift(-horizon - 1) == horizon
    out["realized"] = (bars.close.shift(-horizon - 1) / bars.open.shift(-2) - 1).where(future)
    out["label"] = np.select([out.realized < -FLAT, out.realized > FLAT], [0, 2], default=1)
    out["symbol"] = symbol
    step = max(5, horizon) * MINUTE_MS
    return out.loc[out.decision_ms % step == 0].replace([np.inf, -np.inf], np.nan).dropna(subset=[*FULL, "realized", "atr"])


def splits(rows):
    train = rows.loc[(rows.decision_ms >= FIT_START) & (rows.due_ms < CAL_START) & rows.symbol.isin(DEVELOPMENT)]
    cal = rows.loc[(rows.decision_ms >= CAL_START) & (rows.due_ms < FIT_END) & rows.symbol.isin(DEVELOPMENT)]
    control = rows.loc[(rows.decision_ms >= CONTROL_START) & (rows.due_ms < CONTROL_END) & rows.symbol.isin(CONTROL)]
    return train, cal, control


def fit_predict(name, train, cal, control):
    columns = list(MODELS[name])
    n_by_class = train.label.value_counts().reindex([0, 1, 2], fill_value=0)
    if len(train) < 30 or len(cal) < 15 or n_by_class.min() < 2:
        return None
    conditional = train.groupby("label").realized.mean().reindex([0, 1, 2]).to_numpy()
    if name == "prior":
        def predict(frame):
            return np.tile((n_by_class.to_numpy() + 1) / (len(train) + 3), (len(frame), 1))
    else:
        estimator = (HistGradientBoostingClassifier(max_depth=3, max_iter=80, min_samples_leaf=40, l2_regularization=2,
                     learning_rate=0.06, early_stopping=False, random_state=28) if name == "liquidity_boost" else
                     make_pipeline(StandardScaler(), LogisticRegression(C=0.3, max_iter=300, random_state=28)))
        estimator.fit(train[columns], train.label)

        def predict(frame):
            return estimator.predict_proba(frame[columns])
    validation = predict(cal)
    temperature = fit_temperature(validation, cal.label.to_numpy())
    calibr = scale(validation, temperature)
    p = scale(predict(control), temperature)
    return p, p @ conditional, temperature, float(brier_losses(calibr, cal.label.to_numpy()).mean())


def brier_losses(p, labels):
    return ((p - np.eye(3)[labels]) ** 2).sum(axis=1)


def reliability(p, y):
    groups = []
    for cls, name in enumerate(("down", "flat", "up")):
        for lo, hi in ((0., .2), (.2, .4), (.4, .6), (.6, .8), (.8, 1.01)):
            mask = (p[:, cls] >= lo) & (p[:, cls] < hi)
            if mask.any():
                groups.append({"class": name, "lo": lo, "n": int(mask.sum()), "mean_p": float(p[mask, cls].mean()),
                               "observed": float((y[mask] == cls).mean())})
    return groups


def daily_mean(values, time_ms):
    return pd.Series(values).groupby(np.asarray(time_ms) // DAY_MS).mean().to_numpy()


def interval(values):
    x = np.asarray(values, dtype=float)
    mean = float(x.mean()) if len(x) else 0.0
    if len(x) < 5:
        return {"mean": mean, "lo": None, "hi": None, "p": 1.0}
    rng = np.random.default_rng(28)
    starts = rng.integers(0, len(x), size=(2500, (len(x) + 2) // 3))
    draws = x[((starts[:, :, None] + np.arange(3)) % len(x)).reshape(2500, -1)[:, :len(x)]].mean(axis=1)
    return {"mean": mean, "lo": float(np.quantile(draws, .025)), "hi": float(np.quantile(draws, .975)),
            "p": float((1 + ((draws - mean) >= mean).sum()) / (len(draws) + 1))}


def risk_summary(trades, first, last):
    timeline = np.ones((last - first) // DAY_MS)
    for trade in trades:
        ix = (trade["exit_ms"] - first) // DAY_MS
        if 0 <= ix < len(timeline):
            timeline[ix] *= 1 + trade["return_on_capital"]
    out = {"days": len(timeline), "mean_daily_net": interval(timeline - 1), "p_target_100": None,
           "p_loss_ge_15pct": None, "estimate_status": "insufficient control days or trades"}
    if len(trades) >= 100 and len(timeline) >= 20:
        random = np.random.default_rng(28)
        starts = random.integers(0, len(timeline) - 2, (5000, 3))
        rows = timeline[(starts[:, :, None] + np.arange(3)).reshape(5000, -1)[:, :7]].cumprod(axis=1)
        out.update(p_target_100=float((rows.max(axis=1) >= 10).mean()),
                   p_loss_ge_15pct=float((rows.min(axis=1) <= .85).mean()),
                   estimate_status="conditional seven-day block-resample scenario")
    return out


def encode_json(data, path):
    with path.open("w", encoding="utf8") as stream:
        json.dump(data, stream, indent=2, allow_nan=False)


def run(data: Path, output: Path, predictions: Path):
    paths = {s: file_for(data, s) for s in (*DEVELOPMENT, *CONTROL)}
    fingerprints = {s: hashlib.sha256(p.read_bytes()).hexdigest() for s, p in paths.items()}
    raw = {s: dense(pd.read_parquet(p)) for s, p in paths.items()}
    prep = {s: features(bars, raw[DEVELOPMENT[0]]) for s, bars in raw.items()}
    instruments = asyncio.run(instrument_snapshot({(s, "spot") for s in CONTROL}))
    by_symbol = {s: instruments[s, "spot"] for s in CONTROL}
    result = {"protocol": "stage28_v1", "windows_ms": [FIT_START, CAL_START, FIT_END, CONTROL_START, CONTROL_END],
              "round_trip_taker_assumption": TAKER_COST, "maker_scenarios": MAKER_SCENARIOS,
              "samples": {s: {"sha256": fingerprints[s], "minutes": len(frame), "missing_closes": int(frame.close.isna().sum())}
                          for s, frame in raw.items()}, "horizons": {}}
    comparisons, economic = [], []
    fields = ("model_version", "symbol", "decision_ms", "horizon", "p_down", "p_flat", "p_up", "expected_move",
              "entropy", "realized", "regime")
    implementation = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    with predictions.open("wb") as raw_output, gzip.GzipFile(filename="", fileobj=raw_output, mode="wb", mtime=0) as zipped, \
            io.TextIOWrapper(zipped, encoding="utf-8", newline="") as stream:
        journal = csv.writer(stream)
        journal.writerow(fields)
        for horizon in HORIZONS:
            dataset = pd.concat([samples(bars, prep[s], s, horizon) for s, bars in raw.items()])
            train, cal, control = splits(dataset)
            y = control.label.to_numpy()
            models = {}
            losses = {}
            for name in MODELS:
                if control.empty or (fitted := fit_predict(name, train, cal, control)) is None:
                    models[name] = {"status": "insufficient_data"}
                    economic.append((models[name], 1.0))
                    continue
                p, expected, temperature, cal_loss = fitted
                entropy = -(p * np.log(np.maximum(p, 1e-15))).sum(axis=1) / np.log(3)
                v = hashlib.sha256(json.dumps(["stage28_v1", implementation, horizon, name, MODELS[name],
                                {s: fingerprints[s] for s in DEVELOPMENT}], sort_keys=True).encode()).hexdigest()[:12]
                losses[name] = brier_losses(p, y)
                acc = p.argmax(axis=1) == y
                has_direction = y != 1
                row = {"status": "diagnostic", "version": v, "count": len(y), "accuracy": float(acc.mean()),
                       "direction_accuracy": float(acc[has_direction].mean()) if has_direction.any() else None,
                       "brier": float(losses[name].mean()), "calibration_brier": cal_loss,
                       "log_loss": float(-np.log(np.maximum(p[np.arange(len(y)), y], 1e-15)).mean()),
                       "temperature": temperature, "reliability": reliability(p, y),
                       "per_symbol_brier": {s: float(losses[name][control.symbol.to_numpy() == s].mean()) for s in
                                            CONTROL if s in control.symbol.values}}
                policy = control.assign(expected=expected, entropy=entropy)
                columns = ["symbol", "decision_ms", "entry_ms", "due_ms", "expected", "entropy", "turnover", "range_24h", "atr", "regime"]
                signals = policy[columns].to_dict("records")
                scenarios = {}
                for scenario in ("taker", *MAKER_SCENARIOS):
                    paper, trades = simulate(signals, raw, by_symbol, scenario)
                    paper.update(risk_summary(trades, CONTROL_START, CONTROL_END))
                    scenarios[scenario] = paper
                row["policy"] = scenarios
                baseline_policy = scenarios["taker"]
                economic.append((row, baseline_policy["mean_daily_net"]["p"] if baseline_policy["closed"] else 1.0))
                models[name] = row
                journal.writerows((v, symbol, int(ts), horizon, *probs, float(exp), float(ent), float(real), regime)
                                  for symbol, ts, probs, exp, ent, real, regime in zip(
                    control.symbol, control.decision_ms, p, expected, entropy, control.realized, control.regime))
            for tested, against in (("multiscale", "momentum"), ("liquidity_linear", "multiscale"),
                                    ("liquidity_boost", "liquidity_linear")):
                check = {"horizon": horizon, "model": tested, "baseline": against}
                if tested in losses and against in losses:
                    delta = daily_mean(losses[against] - losses[tested], control.decision_ms)
                    check.update(interval(delta))
                else:
                    check["p"] = 1.0
                comparisons.append(check)
            result["horizons"][str(horizon)] = {"train": len(train), "calibration": len(cal), "control": len(control),
                                                "models": models}
            print(horizon, len(train), len(cal), len(control), {k: (round(m["brier"], 6), m["policy"]["taker"]["closed"])
                  if "brier" in m else None for k, m in models.items()}, flush=True)
    for check, passes in zip(comparisons, holm([check["p"] for check in comparisons])):
        check["passes_holm"] = bool(passes)
    for (model, _), passes in zip(economic, holm([p for _, p in economic])):
        model["net_positive_after_holm"] = bool(passes)
    result["paired_brier_comparisons"] = comparisons
    result["forecast_journal_sha256"] = hashlib.sha256(predictions.read_bytes()).hexdigest()
    encode_json(result, output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--predictions", type=Path, required=True)
    args = parser.parse_args()
    run(args.data, args.output, args.predictions)
