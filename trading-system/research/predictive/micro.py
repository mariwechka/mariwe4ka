"""Order-book and trade-flow collector (OKX public WebSocket), one row per symbol and second.

Isolated: own process and SQLite file (micro.sqlite3), no wallet or order code, never touches the trading databases.
Rows hold only what was observed in that second; a second without data is a gap, never filled in.
"""
import asyncio
import json
import logging
import os
import sqlite3
import time
from pathlib import Path

import httpx
import websockets

from research.predictive.clock import OKXClock

SYMBOLS = ("BTC-USDT", "ETH-USDT", "SOL-USDT")
URL = "wss://ws.okx.com:8443/ws/v5/public"
FLUSH_S = 10
MAX_BYTES = int(os.environ.get("MICRO_MAX_MB", "4096")) << 20
LOG = logging.getLogger("micro")
DDL = """
CREATE TABLE IF NOT EXISTS seconds(
  symbol TEXT NOT NULL, sec INTEGER NOT NULL, bid REAL, ask REAL, bid_sz REAL, ask_sz REAL, microprice REAL,
  spread_bp REAL, imb1 REAL, imb5 REAL, depth_bid5 REAL, depth_ask5 REAL, book_updates INTEGER,
  buy_vol REAL, sell_vol REAL, trades INTEGER, last_px REAL, book_lag_ms INTEGER, trade_lag_ms INTEGER,
  PRIMARY KEY(symbol, sec)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def open_db(root):
    db = sqlite3.connect(Path(root) / "micro.sqlite3", timeout=10)
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript(DDL)
    return db


def book_row(bids, asks):
    """Top-of-book and five-level figures from OKX books5 levels [[px, sz, ...], ...]."""
    bid, bid_sz = float(bids[0][0]), float(bids[0][1])
    ask, ask_sz = float(asks[0][0]), float(asks[0][1])
    db5 = sum(float(p) * float(s) for p, s, *_ in bids[:5])
    da5 = sum(float(p) * float(s) for p, s, *_ in asks[:5])
    mid = (bid + ask) / 2
    return {"bid": bid, "ask": ask, "bid_sz": bid_sz, "ask_sz": ask_sz,
            "microprice": (bid * ask_sz + ask * bid_sz) / (bid_sz + ask_sz),
            "spread_bp": (ask - bid) / mid * 1e4, "imb1": (bid_sz - ask_sz) / (bid_sz + ask_sz),
            "imb5": (db5 - da5) / (db5 + da5), "depth_bid5": db5, "depth_ask5": da5}


class Second:
    """Accumulator for one symbol and one second."""
    def __init__(self):
        self.book, self.updates, self.buy, self.sell, self.trades, self.last = None, 0, 0., 0., 0, None
        self.book_lag, self.trade_lag = [], []

    def row(self, symbol, sec):
        b = self.book or {}
        mean = lambda xs: int(sum(xs) / len(xs)) if xs else None
        return (symbol, sec, b.get("bid"), b.get("ask"), b.get("bid_sz"), b.get("ask_sz"), b.get("microprice"),
                b.get("spread_bp"), b.get("imb1"), b.get("imb5"), b.get("depth_bid5"), b.get("depth_ask5"),
                self.updates, self.buy, self.sell, self.trades, self.last, mean(self.book_lag), mean(self.trade_lag))


class Collector:
    def __init__(self, db):
        self.path = None
        self.db, self.open, self.quality = db, {}, {"reconnects": 0, "out_of_order": 0, "duplicates": 0, "rows": 0}
        self.last_book_ts = {}
        self.seen_trades = {}

    def slot(self, symbol, ts):
        return self.open.setdefault((symbol, ts // 1000), Second())

    def on_message(self, msg, recv_ms):
        arg, data = msg.get("arg", {}), msg.get("data")
        if not data:
            return
        symbol = arg.get("instId")
        if arg.get("channel") == "books5":
            for d in data:
                ts = int(d["ts"])
                if ts < self.last_book_ts.get(symbol, 0):
                    self.quality["out_of_order"] += 1
                    continue
                self.last_book_ts[symbol] = ts
                s = self.slot(symbol, ts)
                s.book, s.updates = book_row(d["bids"], d["asks"]), s.updates + 1
                s.book_lag.append(recv_ms - ts)
        elif arg.get("channel") == "trades":
            seen = self.seen_trades.setdefault(symbol, set())
            for d in data:
                if d["tradeId"] in seen:
                    self.quality["duplicates"] += 1
                    continue
                seen.add(d["tradeId"])
                ts = int(d["ts"])
                s = self.slot(symbol, ts)
                size = float(d["sz"])
                if d["side"] == "buy":
                    s.buy += size
                else:
                    s.sell += size
                s.trades += 1
                s.last = float(d["px"])
                s.trade_lag.append(recv_ms - ts)
            if len(seen) > 20000:
                self.seen_trades[symbol] = set(list(seen)[-5000:])

    def flush(self, now_ms, final=False):
        """Write seconds that ended more than 2 s ago (late messages for them are dropped as out of order)."""
        cutoff = now_ms // 1000 - 2
        done = [k for k in self.open if final or k[1] < cutoff]
        rows = [self.open.pop(k).row(*k) for k in sorted(done, key=lambda k: k[1])]
        if rows and self.path and self.path.stat().st_size > MAX_BYTES:  # disk guard: keep heartbeat, stop growing
            self.quality["paused"] = f"database above {MAX_BYTES >> 20} MB: recording paused"
            rows = []
        if rows:
            self.db.executemany("INSERT OR IGNORE INTO seconds VALUES(" + ",".join("?" * 19) + ")", rows)
            self.quality["rows"] += len(rows)
        self.db.execute("INSERT INTO meta VALUES('quality',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (json.dumps(dict(self.quality, heartbeat_ms=now_ms)),))
        self.db.commit()


async def run(root):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    c = Collector(open_db(root))
    c.path = Path(root) / "micro.sqlite3"
    clock, client = OKXClock(), httpx.AsyncClient()
    sub = {"op": "subscribe", "args": [{"channel": ch, "instId": s} for s in SYMBOLS for ch in ("books5", "trades")]}
    while True:
        try:
            async with websockets.connect(URL, ping_interval=20, max_size=2 ** 22) as ws:
                await ws.send(json.dumps(sub))
                next_flush = time.time() + FLUSH_S
                while True:
                    if time.time() * 1000 - clock.checked_ms > 600_000:
                        try:
                            await clock.calibrate(client)
                        except (httpx.HTTPError, KeyError, ValueError) as exc:
                            LOG.warning("clock calibration failed: %s", exc)
                        c.quality["clock"] = clock.state()
                    raw = await asyncio.wait_for(ws.recv(), timeout=30)
                    c.on_message(json.loads(raw), clock.now())
                    if time.time() >= next_flush:
                        c.flush(clock.now())
                        next_flush = time.time() + FLUSH_S
        except (OSError, asyncio.TimeoutError, websockets.WebSocketException) as exc:
            c.quality["reconnects"] += 1
            LOG.warning("reconnect after %s", exc)
            c.flush(clock.now(), final=True)
            await asyncio.sleep(3)


if __name__ == "__main__":
    asyncio.run(run(os.environ.get("ATS_DATA_DIR", "/app/data")))
