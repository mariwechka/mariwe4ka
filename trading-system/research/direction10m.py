"""Public-data paper experiment for fixed-payout 10-minute direction forecasts."""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import math
import os
import re
import sqlite3
import time
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler

from machine_learning.model import chrono_split, make_features
from research.data import Downloader
from research.small_capital import wilson

MINUTE = 60_000
HORIZON = 10
DURATION = HORIZON * MINUTE
MAX_OPEN_DELAY = 20_000
WARMUP = 240
MIN_EVALUATED = 100
START = 10.0
TARGET = 100.0
MODEL_VERSION = 1
LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class Rules:
    symbol: str = "BTC/USDT"
    payout: float = 0.80   # net profit per dollar staked on a win
    stake: float = 0.25

    def __post_init__(self):
        if not re.fullmatch(r"[A-Z0-9]+/[A-Z0-9]+", self.symbol):
            raise ValueError("expected an OKX spot symbol such as BTC/USDT")
        if not (math.isfinite(self.payout) and self.payout > 0 and 0 < self.stake <= START):
            raise ValueError("payout must be positive and stake must be between zero and $10")

    @property
    def break_even(self) -> float:
        return 1 / (1 + self.payout)


def prepare(candles: pd.DataFrame, now_ms: int) -> tuple[pd.DataFrame, pd.DataFrame]:
    bars = candles.loc[candles["ts"] + MINUTE <= now_ms].copy()
    bars = bars.sort_values("ts").drop_duplicates("ts").set_index("ts", drop=False)
    prices = bars[["open", "high", "low", "close"]]
    valid = np.isfinite(prices).all(axis=1) & prices.gt(0).all(axis=1)
    valid &= prices["high"].ge(prices[["open", "close", "low"]].max(axis=1))
    valid &= prices["low"].le(prices[["open", "close"]].min(axis=1))
    valid &= np.isfinite(bars["volume"]) & bars["volume"].ge(0) & bars["ts"].mod(MINUTE).eq(0)
    bars = bars.loc[valid]
    breaks = bars["ts"].diff().ne(MINUTE).cumsum()
    parts = []
    for _, segment in bars.groupby(breaks):
        if len(segment) <= WARMUP:
            continue
        segment = segment.set_index(pd.to_datetime(segment["ts"], unit="ms", utc=True))
        features = make_features(segment).set_axis(segment["ts"])
        # The label uses the same closing-price rule as paper settlement.
        features["label"] = np.sign(segment["close"].shift(-HORIZON) - segment["close"]).to_numpy()
        parts.append(features.iloc[WARMUP:].replace([np.inf, -np.inf], np.nan))
    return bars, pd.concat(parts) if parts else pd.DataFrame()


def probabilities(model: dict, features: pd.DataFrame) -> np.ndarray:
    values = (features[list(model["columns"])].to_numpy() - model["mean"]) / model["scale"]
    logits = values @ np.asarray(model["coef"]).T + model["intercept"]
    if logits.shape[1] == 1:  # scikit-learn's binary decision function has one column
        logits = np.column_stack((np.zeros(len(logits)), logits[:, 0]))
    scores = np.exp(logits - logits.max(axis=1, keepdims=True))
    raw = scores / scores.sum(axis=1, keepdims=True)
    out = np.zeros((len(features), 3))
    out[:, np.asarray(model["classes"]) + 1] = raw  # down, tie, up
    return out


def pick(row: np.ndarray, rules: Rules) -> tuple[int, float]:
    direction = 1 if row[2] > row[0] else -1
    confidence = float(row[direction + 1])
    return (direction if confidence > rules.break_even else 0), confidence


def evaluate(frame: pd.DataFrame, model: dict, rules: Rules) -> dict:
    count = wins = 0
    next_open = 0
    for ts, label, row in zip(frame.index, frame["label"], probabilities(model, frame)):
        direction, _ = pick(row, rules)
        if ts < next_open or not direction:
            continue
        next_open = ts + DURATION
        count += 1
        wins += int(direction == label)
    lower, _ = wilson(wins, count)
    return {
        "signals": count, "wins": wins, "win_rate": wins / count if count else None,
        "win_rate_lower_bound": lower,
        "net_units": wins * rules.payout - (count - wins),
        "passed": count >= MIN_EVALUATED and lower > rules.break_even,
    }


def fit(features: pd.DataFrame, rules: Rules) -> tuple[dict | None, dict]:
    frame = features.dropna()
    report = {"symbol": rules.symbol, "horizon_minutes": HORIZON, "bars": len(frame),
              "payout": rules.payout, "stake": rules.stake, "starting_balance": START,
              "target_balance": TARGET, "break_even": rules.break_even, "approved": False}
    if len(frame) < 1000:
        return None, report | {"reason": "insufficient labelled history"}
    train, validation, test = (frame.iloc[part] for part in chrono_split(len(frame), HORIZON))
    if train["label"].nunique() < 2:
        return None, report | {"reason": "training needs at least two observed outcomes"}
    x = train.drop(columns="label")
    scaler = StandardScaler().fit(x)
    fitted = LogisticRegression(max_iter=500).fit(scaler.transform(x), train["label"].astype(int))
    model = {"columns": list(x), "mean": scaler.mean_.tolist(), "scale": scaler.scale_.tolist(),
             "coef": fitted.coef_.tolist(), "intercept": fitted.intercept_.tolist(),
             "classes": fitted.classes_.tolist()}
    val = evaluate(validation, model, rules)
    holdout = evaluate(test, model, rules)
    return model, report | {"validation": val, "holdout": holdout, "approved": val["passed"] and holdout["passed"]}


def step(state: dict, bars: pd.DataFrame, features: pd.DataFrame, rules: Rules, now_ms: int) -> list[dict]:
    events = []
    pending = state["pending"]
    if pending:
        target = pending["expiry_ms"] - MINUTE  # candles use opening timestamps
        if target not in bars.index:
            if bars.empty or bars.index[-1] < target + 2 * MINUTE:
                return [{"action": "waiting_for_expiry_candle", "expiry_ms": pending["expiry_ms"]}]
            events.append({"action": "void", **pending, "reason": "missing exact expiry candle",
                           "balance": state["balance"]})
        else:
            end = float(bars.at[target, "close"])
            direction = int(end > pending["entry"]) - int(end < pending["entry"])
            won = direction == pending["direction"]
            change = rules.stake * rules.payout if won else -rules.stake
            state["balance"] = round(state["balance"] + change, 8)
            events.append({"action": "settled", **pending, "expiry_price": end, "win": won,
                           "net": change, "balance": state["balance"]})
        state["pending"] = None
    if bars.empty:
        return events
    ts = int(bars.index[-1])
    close_ms = ts + MINUTE
    if close_ms <= state["last_close_ms"] or now_ms - close_ms > MAX_OPEN_DELAY:
        return events
    state["last_close_ms"] = close_ms
    if ts not in features.index or not state["model"]:
        return events + [{"action": "skip", "reason": "insufficient clean history"}]
    row = features.loc[[ts]].drop(columns="label")
    if row.isna().any(axis=None):
        return events + [{"action": "skip", "reason": "incomplete indicators"}]
    probs = probabilities(state["model"], row)[0]
    direction, confidence = pick(probs, rules)
    event = {"close_ms": close_ms, "up": float(probs[2]), "down": float(probs[0]), "tie": float(probs[1]),
             "estimated_win_probability": confidence}
    if not state["report"]["approved"]:
        return events + [{"action": "skip", **event, "reason": "model did not pass historical checks"}]
    if not direction or not rules.stake <= state["balance"] < TARGET:
        return events + [{"action": "skip", **event, "reason": "payout threshold or balance limit"}]
    state["pending"] = {"start_ms": close_ms, "expiry_ms": close_ms + DURATION,
                        "direction": direction, "arrow": "up" if direction == 1 else "down",
                        "entry": float(bars.at[ts, "close"])}
    return events + [{"action": "paper_open", **event, **state["pending"], "stake": rules.stake}]


def print_json(data: dict) -> None:
    print(json.dumps(data, allow_nan=False), flush=True)


async def run(rules: Rules, root: Path, days: int, watch: bool) -> None:
    dl = Downloader(root)
    try:
        candles = await dl.update(rules.symbol, "1m", days)
        if not watch:
            _, features = prepare(candles, time.time_ns() // 1_000_000)
            _, report = fit(features, rules)
            print_json(report)
            return
        root.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(root / "direction10m.sqlite3", isolation_level=None) as db:
            db.execute("CREATE TABLE IF NOT EXISTS experiment (id INTEGER PRIMARY KEY CHECK(id=1), state TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, event TEXT NOT NULL)")
            config = {"version": MODEL_VERSION, "rules": asdict(rules)}
            db.execute("BEGIN IMMEDIATE")
            saved = db.execute("SELECT state FROM experiment WHERE id=1").fetchone()
            if saved:
                initial = json.loads(saved[0])
                if initial["config"] != config:
                    raise ValueError("this state belongs to different rules; use a separate --data-dir")
            else:
                _, features = prepare(candles, time.time_ns() // 1_000_000)
                model, report = fit(features, rules)
                initial = {"config": config, "model": model, "report": report, "balance": START,
                           "pending": None, "last_close_ms": 0}
                db.execute("INSERT INTO experiment VALUES (1, ?)", (json.dumps(initial),))
            db.commit()
            print_json({"action": "started", "rules": asdict(rules), "balance": initial["balance"],
                        "historical_checks": initial["report"]})
            while True:
                now = time.time_ns() // 1_000_000
                bars, fresh = prepare(candles.tail(WARMUP + HORIZON + 150), now)
                db.execute("BEGIN IMMEDIATE")
                state = json.loads(db.execute("SELECT state FROM experiment WHERE id=1").fetchone()[0])
                if state["pending"]:
                    target = state["pending"]["expiry_ms"] - MINUTE
                    if target in candles["ts"].to_numpy() and target not in bars.index:
                        recovered, _ = prepare(candles.loc[candles["ts"].eq(target)], now)
                        bars = pd.concat((recovered, bars)).sort_index()
                events = step(state, bars, fresh, rules, now)
                db.execute("UPDATE experiment SET state=? WHERE id=1", (json.dumps(state),))
                db.executemany("INSERT INTO events(event) VALUES (?)",
                               ((json.dumps(event),) for event in events if event["action"] != "waiting_for_expiry_candle"))
                db.commit()
                for event in events:
                    print_json(event)
                next_close = int(candles["ts"].max()) + 2 * MINUTE
                await asyncio.sleep(max(5.0, min(60.0, (next_close - now) / 1000)))
                try:
                    candles = await dl.update(rules.symbol, "1m", days)
                except (OSError, RuntimeError):
                    LOG.warning("Public price refresh failed; waiting for a fresh quote", exc_info=True)
    finally:
        await dl.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--symbol", default="BTC/USDT")
    parser.add_argument("--payout", type=float, default=0.80)
    parser.add_argument("--stake", type=float, default=0.25)
    parser.add_argument("--history-days", type=int, default=7)
    parser.add_argument("--data-dir", type=Path, default=Path(os.getenv("DATA_DIR", "data")) / "direction10m")
    parser.add_argument("--watch", action="store_true", help="continue with an isolated virtual account")
    args = parser.parse_args()
    if args.history_days < 1:
        parser.error("--history-days must be positive")
    try:
        rules = Rules(args.symbol, args.payout, args.stake)
    except ValueError as error:
        parser.error(str(error))
    asyncio.run(run(rules, args.data_dir, args.history_days, args.watch))


if __name__ == "__main__":
    main()
