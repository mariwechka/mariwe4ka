"""Compare candles with and without signed OKX trade volume on identical 10-minute labels."""
from __future__ import annotations

import argparse
import time
from datetime import date
from pathlib import Path
from zipfile import ZipFile

import numpy as np
import pandas as pd

from research.data import load
from research.direction10m import Rules, prepare, print_json
from research.direction10m_calibration import calibration_study
from research.direction10m_model import DURATION, MINUTE, fit_models, probabilities
from research.stats import bootstrap_mean

TRADE_FIELDS = {"instrument_name", "trade_id", "side", "size", "created_time"}
FLOW_WINDOWS = (1, 3, 5)


def minute_volumes(archive: Path, instrument: str) -> pd.DataFrame:
    with ZipFile(archive) as source:
        files = [name for name in source.namelist() if name.lower().endswith(".csv")]
        if len(files) != 1:
            raise ValueError(f"expected one CSV in {archive.name}")
        with source.open(files[0]) as csv:
            trades = pd.read_csv(csv, usecols=TRADE_FIELDS)
    sides = trades["side"].str.strip().str.lower()
    if (trades.empty or not trades["instrument_name"].eq(instrument).all()
            or not sides.isin(["buy", "sell"]).all() or not np.isfinite(trades["size"]).all()
            or not trades["size"].gt(0).all() or not trades["created_time"].gt(0).all()):
        raise ValueError(f"invalid instrument, timestamp, side or size in {archive.name}")
    trades["side"] = sides
    conflicts = trades.loc[trades["trade_id"].duplicated(keep=False)].drop_duplicates()
    if conflicts["trade_id"].duplicated().any():
        raise ValueError(f"inconsistent duplicate trades in {archive.name}")
    trades = trades.drop_duplicates("trade_id")
    # UTC minute opening timestamp. It is usable as a feature only after this minute closes.
    minute = trades["created_time"].astype("int64") // MINUTE * MINUTE
    volumes = trades.groupby([minute, "side"])["size"].sum().unstack(fill_value=0)
    return volumes.reindex(columns=["buy", "sell"], fill_value=0).rename_axis("ts")


def matched_features(candles: pd.DataFrame, volumes: pd.DataFrame, now_ms: int) -> tuple[pd.DataFrame, pd.DataFrame, dict]:
    if volumes.index.has_duplicates:
        raise ValueError("trade archives overlap at the minute level")
    volumes = volumes.sort_index()
    bars, features = prepare(candles, now_ms)
    matched = volumes.join(bars[["volume"]], how="inner")
    # Spot trade sizes and OKX candle volume are both in units of the base currency.
    complete = np.isclose(matched["buy"] + matched["sell"], matched["volume"], rtol=1e-4, atol=1e-5)
    matched = matched.loc[complete, ["buy", "sell"]]
    groups = matched.index.to_series().diff().ne(MINUTE).cumsum()
    extra = pd.DataFrame(index=matched.index)
    for window in FLOW_WINDOWS:
        rolling = matched.groupby(groups).transform(lambda group: group.rolling(window).sum())
        total = rolling["buy"] + rolling["sell"]
        extra[f"taker_imbalance_{window}m"] = (rolling["buy"] - rolling["sell"]) / total.where(total > 0)
    expanded = features.join(extra, how="inner").dropna()
    quality = {"archive_minutes": len(volumes), "minutes_with_candle": len(complete),
               "volume_verified_minutes": int(complete.sum()), "labelled_minutes": len(expanded)}
    return features.loc[expanded.index], expanded, quality


def compare(candles: pd.DataFrame, volumes: pd.DataFrame, rules: Rules, now_ms: int) -> dict:
    baseline, expanded, quality = matched_features(candles, volumes, now_ms)
    reference, base_report = fit_models(baseline, rules, model_kinds=("lightgbm",))
    order_flow, flow_report = fit_models(expanded, rules, model_kinds=("lightgbm",))
    result = {"data_quality": quality, "candles_only": base_report, "candles_and_flow": flow_report}
    if reference is None or order_flow is None:
        return result
    start = base_report["holdout_start_ms"]
    if start != flow_report["holdout_start_ms"]:
        raise RuntimeError("comparison requires identical holdout timestamps")
    hold = expanded.loc[start:]
    base_proba = probabilities(reference, baseline.loc[hold.index])
    flow_proba = probabilities(order_flow, hold)
    labels = hold["label"].to_numpy(dtype=int)
    targets = np.eye(3)[labels + 1]
    base_brier = np.square(base_proba - targets).sum(axis=1)
    flow_brier = np.square(flow_proba - targets).sum(axis=1)
    # Thin correlated forecast windows to the 10-minute UTC grid for the paired estimate.
    grid = hold.index % DURATION == 0
    paired = base_brier[grid] - flow_brier[grid]
    interval = bootstrap_mean(paired, n=2000, block=12) if len(paired) >= 5 else None
    result["matched_holdout"] = {
        "minutes": len(hold), "first_ms": start, "last_ms": int(hold.index[-1]),
        "candles_accuracy": float((base_proba.argmax(axis=1) == labels + 1).mean()),
        "flow_accuracy": float((flow_proba.argmax(axis=1) == labels + 1).mean()),
        "candles_brier": float(base_brier.mean()), "flow_brier": float(flow_brier.mean()),
        "paired_brier_improvement": interval,
    }
    return result


def load_market_history(candles_dir: Path, archives_dir: Path, symbol: str,
                        from_day: date, through_day: date) -> tuple[pd.DataFrame, pd.DataFrame]:
    if through_day < from_day:
        raise ValueError("--through-day cannot precede --from-day")
    instrument = symbol.replace("/", "-")
    days = pd.date_range(from_day, through_day)
    paths = [archives_dir / f"{instrument}-trades-{day:%Y-%m-%d}.zip" for day in days]
    missing = [path.name for path in paths if not path.is_file()]
    if missing:
        raise ValueError("missing trade archives: " + ", ".join(missing))
    candles = load(candles_dir, symbol, "1m")
    if candles.empty:
        raise ValueError("minute candle cache is empty")
    return candles, pd.concat(minute_volumes(path, instrument) for path in paths)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candles-dir", type=Path, required=True, help="root of the existing OKX candle cache")
    parser.add_argument("--archives-dir", type=Path, required=True, help="directory with OKX spot daily trade ZIPs")
    parser.add_argument("--symbol", default="BTC/USDT")
    parser.add_argument("--payout", type=float, default=0.80)
    parser.add_argument("--from-day", type=date.fromisoformat, required=True)
    parser.add_argument("--through-day", type=date.fromisoformat, required=True)
    parser.add_argument("--calibrate", action="store_true", help="compare claimed probabilities before and after calibration")
    args = parser.parse_args()
    try:
        rules = Rules(args.symbol, args.payout)
        candles, volumes = load_market_history(args.candles_dir, args.archives_dir, rules.symbol,
                                               args.from_day, args.through_day)
    except ValueError as error:
        parser.error(str(error))
    now_ms = time.time_ns() // 1_000_000
    if args.calibrate:
        _, features, quality = matched_features(candles, volumes, now_ms)
        result = {"data_quality": quality, "calibration_study": calibration_study(features, rules)}
    else:
        result = compare(candles, volumes, rules, now_ms)
    print_json({"from_day": str(args.from_day), "through_day": str(args.through_day), **result})


if __name__ == "__main__":
    main()
