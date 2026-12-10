"""Freeze two OKX models, then score them against a disjoint later archive."""
from __future__ import annotations

import argparse
import hashlib
import json
import time
from dataclasses import asdict
from datetime import date, datetime, time as day_time, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from research.direction10m import MAX_PAPER_DRAWDOWN, START, TARGET, Rules, print_json
from research.direction10m_calibration import fit_temperature, scale
from research.direction10m_flow import load_market_history, matched_features
from research.direction10m_model import (
    DURATION, MINUTE, PROBABILITY_BUFFER, _prior, _score, _signals_from_probabilities, _train, probabilities,
)

ARCHIVE_TZ = timezone(timedelta(hours=8))
VERSION = 1


def archive_start(day: date) -> int:
    return int(datetime.combine(day, day_time.min, ARCHIVE_TZ).timestamp() * 1000)


def _digest(contents: dict) -> str:
    serialized = json.dumps(contents, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(serialized.encode()).hexdigest()


def _policy(rules: Rules) -> dict:
    return {"horizon_ms": DURATION, "signal_probability_floor": rules.break_even + PROBABILITY_BUFFER,
            "initial_balance": START, "target_balance": TARGET, "maximum_drawdown": MAX_PAPER_DRAWDOWN}


def _check_pair(baseline: pd.DataFrame, augmented: pd.DataFrame) -> None:
    if (baseline.empty or not baseline.index.is_monotonic_increasing or not baseline.index.is_unique
            or not baseline["label"].equals(augmented["label"])):
        raise ValueError("comparison requires identical ordered timestamps and labels")


def freeze(baseline: pd.DataFrame, augmented: pd.DataFrame, rules: Rules, cutoff_ms: int) -> dict:
    _check_pair(baseline, augmented)
    usable = _prior(augmented, cutoff_ms)
    if len(usable) < 1000:
        raise ValueError("insufficient data before freeze cutoff")
    calibration_start = int(usable.index[int(len(usable) * 0.8)])
    latest_known = int(usable.index[-1]) + DURATION + MINUTE
    models = {}
    for name, frame in (("candles", baseline), ("candles_and_flow", augmented)):
        clean = frame.loc[usable.index]
        train = _prior(clean, calibration_start)
        calibration = clean.loc[calibration_start:]
        if train["label"].nunique() < 2:
            raise ValueError("training needs at least two distinct outcomes")
        model = _train(train, "lightgbm")
        temperature = fit_temperature(probabilities(model, calibration), calibration["label"].to_numpy(dtype=int) + 1)
        models[name] = {"model": model, "temperature": temperature,
                        "training_rows": len(train), "calibration_rows": len(calibration),
                        "training_first_ms": int(train.index[0]), "calibration_first_ms": calibration_start}
    contents = {"version": VERSION, "rules": asdict(rules), "cutoff_ms": cutoff_ms,
                "last_known_outcome_ms": latest_known, "policy": _policy(rules), "models": models}
    return {"sha256": _digest(contents), "contents": contents}


def wallet(signals: list[tuple[int, int]], rules: Rules) -> dict:
    balance = peak = START
    count = wins = 0
    max_drawdown = 0.0
    stop = None
    for arrow, outcome in signals:
        won = arrow == outcome
        balance = round(balance + (rules.stake * rules.payout if won else -rules.stake), 8)
        count += 1
        wins += int(won)
        peak = max(peak, balance)
        max_drawdown = max(max_drawdown, (peak - balance) / peak)
        if balance <= peak * (1 - MAX_PAPER_DRAWDOWN):
            stop = "drawdown"
        elif balance < rules.stake:
            stop = "low_balance"
        elif balance >= TARGET:
            stop = "target"
        if stop:
            break
    return {"start": START, "end": balance, "net": round(balance - START, 8),
            "max_drawdown": max_drawdown, "simulated_bets": count, "wins": wins, "stop": stop}


def validate_frozen(frozen: dict) -> dict:
    contents = frozen["contents"]
    if frozen["sha256"] != _digest(contents) or contents["version"] != VERSION:
        raise ValueError("frozen model checksum or version mismatch")
    if contents["policy"] != _policy(Rules(**contents["rules"])):
        raise ValueError("current evaluation policy differs from the frozen policy")
    if contents["last_known_outcome_ms"] > contents["cutoff_ms"]:
        raise ValueError("training labels cross the freeze boundary")
    return contents


def evaluate(baseline: pd.DataFrame, augmented: pd.DataFrame, frozen: dict) -> dict:
    contents = validate_frozen(frozen)
    rules = Rules(**contents["rules"])
    _check_pair(baseline, augmented)
    if baseline.index.min() < contents["cutoff_ms"]:
        raise ValueError("evaluation starts before the freeze cutoff")
    actual = baseline["label"].to_numpy(dtype=int) + 1
    targets = np.eye(3)[actual]
    evaluations = {}
    for name, frame in (("candles", baseline), ("candles_and_flow", augmented)):
        locked = contents["models"][name]
        forecast = scale(probabilities(locked["model"], frame), locked["temperature"])
        signals = _signals_from_probabilities(frame, forecast, rules)
        evaluations[name] = {
            "all_forecast_accuracy": float((forecast.argmax(axis=1) == actual).mean()),
            "brier": float(np.square(forecast - targets).sum(axis=1).mean()),
            "candidate_signals": _score(signals, rules),
            "paper_wallet": wallet(signals, rules),
        }
    return {"frozen_sha256": frozen["sha256"], "minutes": len(baseline), "rules": contents["rules"],
            "policy": contents["policy"],
            "first_ms": int(baseline.index[0]), "last_ms": int(baseline.index[-1]),
            "evaluations": evaluations}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("freeze", "evaluate"))
    parser.add_argument("--frozen", type=Path, required=True)
    parser.add_argument("--candles-dir", type=Path, required=True)
    parser.add_argument("--archives-dir", type=Path, required=True)
    parser.add_argument("--from-day", type=date.fromisoformat, required=True)
    parser.add_argument("--through-day", type=date.fromisoformat, required=True)
    parser.add_argument("--symbol", help="instrument to freeze (default: BTC/USDT)")
    parser.add_argument("--payout", type=float, help="net payout to freeze (default: 0.8)")
    args = parser.parse_args()
    try:
        if args.operation == "evaluate":
            if args.symbol is not None or args.payout is not None:
                raise ValueError("evaluation uses the symbol and payout stored in the frozen file")
            frozen = json.loads(args.frozen.read_text())
            contents = validate_frozen(frozen)
            if archive_start(args.from_day) < contents["cutoff_ms"]:
                raise ValueError("evaluation archives overlap the training period")
            rules = Rules(**contents["rules"])
        else:
            defaults = Rules()
            rules = Rules(args.symbol if args.symbol is not None else defaults.symbol,
                          args.payout if args.payout is not None else defaults.payout)
        candles, trades = load_market_history(args.candles_dir, args.archives_dir, rules.symbol,
                                               args.from_day, args.through_day)
        baseline, augmented, quality = matched_features(candles, trades, time.time_ns() // 1_000_000)
        if args.operation == "freeze":
            cutoff = archive_start(args.through_day + timedelta(days=1))
            frozen = freeze(baseline, augmented, rules, cutoff)
            with args.frozen.open("x", encoding="utf-8") as file:
                json.dump(frozen, file, allow_nan=False)
            print_json({"sha256": frozen["sha256"], "cutoff_ms": cutoff, "data_quality": quality})
        else:
            print_json({"data_quality": quality, **evaluate(baseline, augmented, frozen)})
    except (OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
