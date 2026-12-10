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
from machine_learning.model import make_features
from research.data import Downloader
from research.direction10m_model import DURATION, HORIZON, MINUTE, fit_models, pick, probabilities

MAX_OPEN_DELAY = 20_000
WARMUP = 240
LIVE_LOOKBACK = 1440 + WARMUP + HORIZON
START = 10.0
TARGET = 100.0
MAX_PAPER_DRAWDOWN = 0.20
MODEL_VERSION = 2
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
    bars = candles.loc[candles["ts"] + MINUTE <= now_ms].reset_index(drop=True)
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
        features = make_features(segment)
        close = segment["close"]
        low = segment["low"].rolling(30).min()
        high = segment["high"].rolling(30).max()
        features["range_position_30m"] = (close - low) / (high - low)
        features["return_5m"] = close.pct_change(5)
        features["return_10m"] = close.pct_change(10)
        features["return_30m"] = close.pct_change(30)
        features["trend_efficiency_15m"] = close.diff(15).abs() / close.diff().abs().rolling(15).sum()
        returns = close.pct_change()
        features["relative_volatility"] = returns.rolling(10).std() / returns.rolling(60).std()
        # The label uses the same closing-price rule as paper settlement.
        features["label"] = np.sign(close.shift(-HORIZON) - close)
        features = features.set_axis(segment["ts"])
        parts.append(features.iloc[WARMUP:].replace([np.inf, -np.inf], np.nan))
    return bars, pd.concat(parts) if parts else pd.DataFrame()


def fit(features: pd.DataFrame, rules: Rules) -> tuple[dict | None, dict]:
    model, report = fit_models(features, rules)
    return model, report | {"starting_balance": START, "target_balance": TARGET}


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
            shadow = pending.get("shadow", False)
            if not shadow:
                state["balance"] = round(state["balance"] + change, 8)
                state["peak"] = max(state.get("peak", START), state["balance"])
                if state["balance"] <= state["peak"] * (1 - MAX_PAPER_DRAWDOWN):
                    state["loss_limit_reached"] = True
            events.append({"action": "shadow_settled" if shadow else "settled", **pending,
                           "expiry_price": end, "win": won, "net": 0 if shadow else change,
                           "hypothetical_net": change, "balance": state["balance"]})
        state["pending"] = None
    if bars.empty:
        return events
    ts = int(bars.index[-1])
    close_ms = ts + MINUTE
    if close_ms <= state["last_close_ms"] or not 0 <= now_ms - close_ms <= MAX_OPEN_DELAY:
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
    if not direction:
        return events + [{"action": "skip", **event, "reason": "payout-adjusted probability is too low"}]
    reason = None
    if not state["report"]["approved"]:
        reason = "model did not pass historical checks"
    elif state.get("loss_limit_reached") or not rules.stake <= state["balance"] < TARGET:
        reason = "paper balance or drawdown limit"
    state["pending"] = {"start_ms": close_ms, "expiry_ms": close_ms + DURATION,
                        "direction": direction, "arrow": "up" if direction == 1 else "down",
                        "entry": float(bars.at[ts, "close"]), "shadow": reason is not None,
                        "observed_ms": now_ms}
    if reason:
        return events + [{"action": "shadow_open", **event, **state["pending"], "reason": reason}]
    return events + [{"action": "paper_open", **event, **state["pending"], "stake": rules.stake}]


def print_json(data: dict) -> None:
    print(json.dumps(data, allow_nan=False), flush=True)


def status(root: Path) -> dict:
    path = root / "direction10m.sqlite3"
    if not path.exists():
        return {"status": "not_started"}
    with sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True) as db:
        db.execute("BEGIN")
        saved = db.execute("SELECT state FROM experiment WHERE id=1").fetchone()
        if not saved:
            return {"status": "not_started"}
        state = json.loads(saved[0])
        stats = db.execute("""
            SELECT json_extract(event, '$.action'), COUNT(*),
                   SUM(CASE WHEN json_extract(event, '$.win') THEN 1 ELSE 0 END)
            FROM events GROUP BY 1
        """).fetchall()
    latest = state.get("last_confirmed_close_ms")
    age = (time.time_ns() // 1_000_000 - latest) / 1000 if latest is not None else None
    return {
        "balance": state["balance"], "peak": state.get("peak", START),
        "loss_limit_reached": state.get("loss_limit_reached", False), "rules": state["config"]["rules"],
        "report": state["report"], "pending": state["pending"], "last_close_ms": state["last_close_ms"],
        "last_confirmed_close_ms": latest, "candle_age_s": age,
        "feed_status": "fresh" if age is not None and 0 <= age <= 80 else "stale",
        "events": {name: {"count": count, "wins": wins} for name, count, wins in stats},
    }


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
            initial = json.loads(saved[0]) if saved else {
                "balance": START, "pending": None, "last_close_ms": 0,
            }
            saved_config = initial.get("config", config)
            if saved_config["rules"] != config["rules"] or saved_config["version"] not in (1, MODEL_VERSION):
                raise ValueError("this state belongs to different rules or an unsupported version")
            if not saved or saved_config["version"] == 1:
                _, features = prepare(candles, time.time_ns() // 1_000_000)
                model, report = fit(features, rules)
                peaks = db.execute("SELECT MAX(json_extract(event, '$.balance')) FROM events").fetchone()[0]
                peak = max(START, initial["balance"], peaks or 0)
                initial.update(config=config, model=model, report=report, peak=peak,
                               loss_limit_reached=initial["balance"] <= peak * (1 - MAX_PAPER_DRAWDOWN))
                db.execute("INSERT INTO experiment VALUES (1, ?) ON CONFLICT(id) DO UPDATE SET state=excluded.state",
                           (json.dumps(initial),))
            db.commit()
            print_json({"action": "started", "rules": asdict(rules), "balance": initial["balance"],
                        "historical_checks": initial["report"]})
            while True:
                now = time.time_ns() // 1_000_000
                bars, fresh = prepare(candles.tail(LIVE_LOOKBACK), now)
                db.execute("BEGIN IMMEDIATE")
                state = json.loads(db.execute("SELECT state FROM experiment WHERE id=1").fetchone()[0])
                if not bars.empty:
                    state["last_confirmed_close_ms"] = int(bars.index[-1]) + MINUTE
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
    parser.add_argument("--history-days", type=int, default=21)
    parser.add_argument("--data-dir", type=Path, default=Path(os.getenv("DATA_DIR", "data")) / "direction10m")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--watch", action="store_true", help="continue with an isolated virtual account")
    mode.add_argument("--status", action="store_true", help="show saved balance, forecast and statistics")
    args = parser.parse_args()
    if args.status:
        print_json(status(args.data_dir))
        return
    if args.history_days < 1:
        parser.error("--history-days must be positive")
    try:
        rules = Rules(args.symbol, args.payout, args.stake)
    except ValueError as error:
        parser.error(str(error))
    asyncio.run(run(rules, args.data_dir, args.history_days, args.watch))


if __name__ == "__main__":
    main()
