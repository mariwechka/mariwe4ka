"""Public OKX spot tape and isolated, virtual-only fixed-time contracts."""
from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import sqlite3
from collections import deque
from contextlib import closing
from pathlib import Path

from websockets.asyncio.client import connect

from research.market import OKXPublic
from research.okx_clock import wall_ms

SYMBOLS = ("BTC-USDT", "ETH-USDT", "SOL-USDT")
HORIZONS = (5, 10, 15, 30, 60, 120, 180, 300, 600, 900)
PAYOUTS = (70, 75, 80, 85, 90, 95)
START = 10_000_000
SCALE = 1_000_000
ENTRY_MAX_MS = 1_500
SETTLE_WINDOW_MS = 2_000
LOG = logging.getLogger(__name__)

DDL = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS forecasts (
  id INTEGER PRIMARY KEY, symbol TEXT NOT NULL, horizon INTEGER NOT NULL, issued_ms INTEGER NOT NULL,
  entry_ms INTEGER NOT NULL, expires_ms INTEGER NOT NULL, entry REAL NOT NULL, direction TEXT NOT NULL,
  features TEXT NOT NULL, probabilities TEXT, model TEXT, lag_ms REAL NOT NULL,
  exit_ms INTEGER, exit REAL, outcome TEXT, UNIQUE(symbol,horizon,issued_ms)
);
CREATE INDEX IF NOT EXISTS forecasts_pending ON forecasts(symbol, expires_ms) WHERE outcome IS NULL;
CREATE INDEX IF NOT EXISTS forecasts_horizon ON forecasts(symbol, horizon, issued_ms);
CREATE TABLE IF NOT EXISTS accounts (payout INTEGER PRIMARY KEY, balance INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS wagers (
  forecast_id INTEGER NOT NULL, payout INTEGER NOT NULL, stake INTEGER NOT NULL,
  result TEXT, pnl INTEGER, balance_after INTEGER, PRIMARY KEY(forecast_id,payout)
);
CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def database_path(root):
    return Path(root) / "fixed_time.sqlite3"


def open_db(root, *, readonly=False):
    path = database_path(root)
    db = sqlite3.connect(path.as_uri() + "?mode=ro" if readonly else path, uri=readonly, timeout=3)
    db.row_factory = sqlite3.Row
    if not readonly:
        # Stage 45: once a checkpoint completes, shrink the WAL back to 64 MB (it had grown to 250 MB). Durability unchanged.
        db.execute("PRAGMA journal_size_limit=67108864")
    return db


def initialize(db):
    db.executescript(DDL)
    with db:
        db.executemany("INSERT OR IGNORE INTO accounts VALUES (?, ?)", [(payout, START) for payout in PAYOUTS])


def set_meta(db, key, value):
    with db:
        db.execute("INSERT INTO metadata VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                   (key, json.dumps(value, allow_nan=False)))


def trade_outcome(entry, exit_price):
    return "UP" if exit_price > entry else "DOWN" if exit_price < entry else "FLAT"


def resolve(db, symbol=None, tick=None, *, clock_ms=None):
    """First observed eligible exchange trade at or after expiry. Any interrupted window is void."""
    if symbol is None:
        rows = db.execute("SELECT * FROM forecasts WHERE outcome IS NULL").fetchall()
    else:
        cutoff = tick[0] if tick else clock_ms - SETTLE_WINDOW_MS
        rows = db.execute("SELECT * FROM forecasts WHERE symbol=? AND outcome IS NULL AND expires_ms<=?",
                          (symbol, cutoff)).fetchall()
    with db:
        for row in rows:
            valid = tick and 0 <= tick[0] - row["expires_ms"] <= SETTLE_WINDOW_MS
            result = trade_outcome(row["entry"], tick[1]) if valid else "VOID"
            db.execute("UPDATE forecasts SET exit_ms=?,exit=?,outcome=? WHERE id=? AND outcome IS NULL",
                       (tick[0] if valid else None, tick[1] if valid else None, result, row["id"]))
            wagers = db.execute("SELECT * FROM wagers WHERE forecast_id=? AND result IS NULL", (row["id"],)).fetchall()
            for bet in wagers:
                if result in ("VOID", "FLAT"):
                    verdict, pnl = "refund", 0
                elif result == row["direction"]:
                    verdict, pnl = "win", bet["stake"] * bet["payout"] // 100
                else:
                    verdict, pnl = "loss", -bet["stake"]
                balance = db.execute("UPDATE accounts SET balance=balance+? WHERE payout=? RETURNING balance",
                                     (bet["stake"] + pnl, bet["payout"])).fetchone()[0]
                db.execute("UPDATE wagers SET result=?,pnl=?,balance_after=? WHERE forecast_id=? AND payout=?",
                           (verdict, pnl, balance, row["id"], bet["payout"]))


def issue(db, symbol, now, tick, features, models, stake):
    from research.fixed_time_models import predict

    with db:
        for horizon in HORIZONS:
            model = models.get((symbol, horizon))
            direction, probabilities, lower = predict(features, model)
            row = db.execute("""INSERT OR IGNORE INTO forecasts
                (symbol,horizon,issued_ms,entry_ms,expires_ms,entry,direction,features,probabilities,model,lag_ms)
                VALUES (?,?,?,?,?,?,?,?,?,?,?) RETURNING id""",
                (symbol, horizon, now, tick[0], now + horizon * 1000, tick[1], direction,
                 json.dumps(features), json.dumps(probabilities) if probabilities else None,
                 model["version"] if model else None, tick[2])).fetchone()
            if not row or horizon != 60 or direction == "HOLD" or lower is None or stake <= 0:
                continue
            for payout in PAYOUTS:
                if lower <= 1 / (1 + payout / 100):
                    continue
                # Each account has one open position and fixed stake regardless of previous outcomes.
                if db.execute("SELECT 1 FROM wagers WHERE payout=? AND result IS NULL", (payout,)).fetchone():
                    continue
                debit = db.execute("UPDATE accounts SET balance=balance-? WHERE payout=? AND balance>=? RETURNING balance",
                                   (stake, payout, stake)).fetchone()
                if debit:
                    db.execute("INSERT INTO wagers(forecast_id,payout,stake) VALUES (?,?,?)", (row[0], payout, stake))


class Tape:
    def __init__(self):
        self.trades = deque()
        self.book = None
        self.lab_book = None
        self.last_issue = 0
        self.next_expiry = None
        self.last_tick = None
        self.recent_ids = deque(maxlen=256)

    def returns(self, stamp, price):
        out = []
        for seconds in (5, 15, 60):
            earlier = next((r for r in reversed(self.trades) if r[0] <= stamp - seconds * 1000), None)
            out.append(price / earlier[1] - 1 if earlier else 0.0)
        return out

    def features(self, stamp, price, peers):
        short, medium, trend = self.returns(stamp, price)
        recent = [r for r in self.trades if r[0] >= stamp - 15_000]
        buy = sum(r[2] for r in recent if r[3] == "buy")
        sell = sum(r[2] for r in recent if r[3] == "sell")
        changes = [math.log(b[1] / a[1]) for a, b in zip(recent, recent[1:])]
        depth_buy, depth_sell, spread = self.book[1:] if self.book else (0, 0, 0)
        imbalance = (depth_buy - depth_sell) / (depth_buy + depth_sell) if depth_buy + depth_sell else 0.0
        peer_moves = [peer.returns(peer.last_tick[0], peer.last_tick[1])[1] for peer in peers
                      if peer.last_tick and abs(stamp - peer.last_tick[0]) <= ENTRY_MAX_MS]
        return [short, medium, trend, short - medium / 3, math.sqrt(sum(v * v for v in changes)),
                (buy - sell) / (buy + sell) if buy + sell else 0.0, imbalance, spread,
                math.log1p(buy + sell), math.log1p(depth_buy + depth_sell),
                sum(peer_moves) / len(peer_moves) if peer_moves else 0.0]


def _fresh(clock, ts):
    bounds = clock.age_bounds(ts)
    return bounds if bounds and -1000 <= bounds[0] <= bounds[1] and 0 <= bounds[1] <= ENTRY_MAX_MS else None


async def consume(db, clock, models, stake, laboratory=None, *, gap_reason="process_gap"):
    from research.fixed_lab_shadow import BookWindow

    tape = {symbol: Tape() for symbol in SYMBOLS}
    shadow_books = {symbol: BookWindow() for symbol in SYMBOLS} if laboratory else {}
    coverage_gaps = dict.fromkeys(SYMBOLS, gap_reason)
    async with connect("wss://ws.okx.com:8443/ws/v5/public", open_timeout=10, max_queue=32) as ws:
        await ws.send(json.dumps({"op": "subscribe", "args": [
            {"channel": channel, "instId": symbol} for symbol in SYMBOLS for channel in ("trades", "books5")
        ]}))
        last_heartbeat = 0
        while True:
            packet = json.loads(await asyncio.wait_for(ws.recv(), 20))
            if packet.get("event") == "error":
                raise RuntimeError("OKX public subscription rejected")
            arg = packet.get("arg") or {}
            market = tape.get(arg.get("instId"))
            if market is None:
                continue
            symbol = arg["instId"]
            for row in sorted(packet.get("data", []), key=lambda item: int(item["ts"])):
                ts = int(row["ts"])
                ages = _fresh(clock, ts)
                if not ages:
                    if arg["channel"] == "trades":
                        coverage_gaps.setdefault(symbol, "trade_freshness_gap")
                    continue
                if arg["channel"] == "books5" and row["bids"] and row["asks"]:
                    bid, ask = float(row["bids"][0][0]), float(row["asks"][0][0])
                    if 0 < bid <= ask and (not market.book or ts >= market.book[0]):
                        depths = sum(float(x[1]) for x in row["bids"]), sum(float(x[1]) for x in row["asks"])
                        prior_depth = sum(market.book[1:3]) if market.book else 0
                        delta = sum(depths) / prior_depth - 1 if prior_depth else 0
                        dt = (ts - market.book[0]) / 1000 if market.book else 0
                        speed = ((bid + ask) / (market.lab_book[0] + market.lab_book[1]) - 1) / dt if dt > 0 else 0
                        market.book = (ts, *depths, (ask - bid) / ((ask + bid) / 2))
                        market.lab_book = (bid, ask, delta, speed)
                        if laboratory is not None:
                            shadow_books[symbol].record(ts, row["bids"], row["asks"])
                if arg["channel"] != "trades":
                    continue
                identity = row["tradeId"]
                if identity in market.recent_ids or (market.last_tick and ts < market.last_tick[0]):
                    continue
                market.recent_ids.append(identity)
                price, size = float(row["px"]), float(row["sz"])
                if not (math.isfinite(price) and math.isfinite(size) and price > 0 and size > 0):
                    continue
                market.trades.append((ts, price, size, row["side"]))
                while market.trades[0][0] < ts - 65_000:
                    market.trades.popleft()
                lag = (ages[0] + ages[1]) / 2
                market.last_tick = (ts, price, lag)
                # Use the upper bound on venue-now: expiry is never earlier than actual issue plus horizon.
                venue_now = math.ceil(ts + max(0, ages[1]))
                if market.next_expiry is not None and ts >= market.next_expiry:
                    resolve(db, symbol, market.last_tick)
                    market.next_expiry = db.execute(
                        "SELECT min(expires_ms) FROM forecasts WHERE symbol=? AND outcome IS NULL", (symbol,)).fetchone()[0]
                if venue_now - market.last_issue >= 5_000 and market.book and _fresh(clock, market.book[0]):
                    features = market.features(ts, price, [peer for peer in tape.values() if peer is not market])
                    issue(db, symbol, venue_now, market.last_tick, features, models, stake)
                    market.last_issue = venue_now
                    market.next_expiry = min(market.next_expiry or venue_now + 5000, venue_now + 5000)
                if laboratory is not None:
                    try:
                        laboratory.on_tick(symbol, ts, price, size, lag, math.floor(ts + ages[0]),
                                           venue_now, tape, lambda stamp: _fresh(clock, stamp), coverage_gaps,
                                           shadow_books)
                    except (KeyError, IndexError, TypeError, ValueError, sqlite3.Error):
                        # A lab calculation failure never stops the protected feed.
                        LOG.exception("active Paper lab tick failed")
                if venue_now - last_heartbeat >= 5_000:
                    last_heartbeat = venue_now
                    set_meta(db, "feed", {"state": "connected", "heartbeat_ms": int(wall_ms()),
                                          "clock": clock.status()})
                    for key in tape:
                        resolve(db, key, clock_ms=math.floor(ts + ages[0]))


async def run(root):
    import fcntl
    from research.fixed_time_models import refresh
    from research.fixed_lab import Laboratory, cancel_queued, initialize_lab
    from research.fixed_lab_ops import maintain, maintain_adaptive, maintain_backups, maintain_execution, maintain_shadow

    path = Path(root)
    path.mkdir(parents=True, exist_ok=True)
    stake_quote = float(os.environ.get("FIXED_TIME_STAKE", "0.10"))
    if not 0 <= stake_quote <= 0.25:
        raise ValueError("FIXED_TIME_STAKE must be between 0 and 0.25 USDT")
    with (path / "fixed_time.lock").open("a") as lock, closing(open_db(path)) as db:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        initialize(db)
        initialize_lab(db, active_execution=True)
        resolve(db)
        cancel_queued(db, "process_restart")
        models = {}
        lab_models = {}
        adaptive_models = {}
        seed = {}
        clients = OKXPublic(str(path), calibrated_clock=True)
        clock = clients.clock
        tasks = [asyncio.create_task(clock.run()), asyncio.create_task(refresh(path, models)),
                 asyncio.create_task(maintain(path, lab_models)), asyncio.create_task(maintain_backups(path)),
                 asyncio.create_task(refresh_context(clients, seed)), asyncio.create_task(maintain_shadow(path)),
                 asyncio.create_task(maintain_adaptive(path, adaptive_models)),
                 asyncio.create_task(maintain_execution(path))]
        try:
            gap_reason = "process_gap"
            while True:
                try:
                    await consume(db, clock, models, round(stake_quote * SCALE), Laboratory(db, seed, lab_models, adaptive_models),
                                  gap_reason=gap_reason)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    LOG.exception("fixed-time public feed interrupted")
                    resolve(db)
                    cancel_queued(db, "feed_interrupted")
                    gap_reason = "websocket_gap"
                    set_meta(db, "feed", {"state": "reconnecting", "heartbeat_ms": int(wall_ms())})
                    await asyncio.sleep(3)
        finally:
            resolve(db)
            cancel_queued(db, "process_stopped")
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await clients.close()


async def context_seed(client):
    async def load(symbol):
        try:
            rows = await asyncio.wait_for(client.dl._get("/api/v5/market/candles",
                {"instId": symbol, "bar": "1m", "limit": "300"}), timeout=5)
            return symbol, client.dl._rows(rows).sort_values("ts").drop_duplicates("ts")
        except (TimeoutError, ValueError, RuntimeError, KeyError, IndexError):
            LOG.warning("closed-minute context unavailable for %s", symbol)
            return symbol, None

    return {symbol: frame for symbol, frame in await asyncio.gather(*(load(s) for s in SYMBOLS)) if frame is not None}


async def refresh_context(client, seed):
    while True:
        seed.update(await context_seed(client))
        await asyncio.sleep(30)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    asyncio.run(run(Path(os.environ.get("DATA_DIR", "./data")).resolve()))
