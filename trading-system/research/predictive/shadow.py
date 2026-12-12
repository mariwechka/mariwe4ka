"""Isolated shadow service: one decision a minute, settled on real OKX trades. No wallet, no orders.

Own database (predictive.sqlite3), own public REST polling; never touches fixed_time.sqlite3 or PostgreSQL.
Entry and settlement follow the laboratory rules: the first OKX trade 100-1800 ms after the decision, at most
15 bp away from the reference; the first trade in [expiry, expiry + 2000 ms]; FLAT and VOID return the stake.
"""
import asyncio
import json
import logging
import os
import sqlite3
import time
from pathlib import Path

import httpx
import numpy as np
import pandas as pd

from research.predictive.bundle import Predictor
from research.predictive.decision import decide
from research.predictive.features import MINUTE, build

SYMBOLS = ("BTC-USDT", "ETH-USDT", "SOL-USDT")
ENTRY_WINDOW = (100, 1800)
SETTLE_WINDOW = 2000
MAX_SLIP_BP = 15
BUFFER = 1600
LOG = logging.getLogger("predictive")
TASKS = set()  # keeps entry tasks referenced until they finish
DDL = """
CREATE TABLE IF NOT EXISTS decisions(
  id INTEGER PRIMARY KEY, bar_ms INTEGER NOT NULL UNIQUE, decision_ms INTEGER NOT NULL, action TEXT NOT NULL, model TEXT,
  symbol TEXT, horizon INTEGER, p_up REAL, p_flat REAL, ev REAL, reference REAL, detail TEXT NOT NULL,
  state TEXT NOT NULL, entry_ms INTEGER, entry REAL, expires_ms INTEGER, exit_ms INTEGER, exit REAL,
  outcome TEXT, result REAL, void_reason TEXT);
CREATE INDEX IF NOT EXISTS decisions_open ON decisions(state);
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def open_db(root):
    db = sqlite3.connect(Path(root) / "predictive.sqlite3", timeout=10)
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript(DDL)
    return db


def set_meta(db, key, value):
    db.execute("INSERT INTO meta VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, json.dumps(value)))


def first_trade(trades, lo, hi):
    """Earliest trade with lo <= ts <= hi; trades are OKX rows (newest first)."""
    inside = [(int(t["ts"]), float(t["px"])) for t in trades if lo <= int(t["ts"]) <= hi]
    return min(inside) if inside else None


def outcome(direction, entry, exit_price):
    if exit_price == entry:
        return "FLAT", 0.
    won = (exit_price > entry) == (direction == "UP")
    return ("WIN", .85) if won else ("LOSS", -1.)


class Feed:
    def __init__(self, client):
        self.client = client
        self.okx = {s: pd.DataFrame() for s in SYMBOLS}
        self.binance = {s: pd.DataFrame() for s in SYMBOLS}

    async def _okx(self, symbol, path, after=None, limit=100):
        params = {"instId": symbol, "bar": "1m", "limit": limit}
        if after:
            params["after"] = after
        r = await self.client.get(f"https://www.okx.com/api/v5/market/{path}", params=params)
        r.raise_for_status()
        rows = [x for x in r.json()["data"] if x[8] == "1"]
        return pd.DataFrame([[int(x[0]), *map(float, (x[1], x[2], x[3], x[4], x[5], x[7]))] for x in rows],
                            columns=["ts", "open", "high", "low", "close", "volume", "quote_volume"])

    async def _binance(self, symbol, start=None, limit=1000):
        params = {"symbol": symbol.replace("-", ""), "interval": "1m", "limit": limit}
        if start:
            params["startTime"] = start
        r = await self.client.get("https://data-api.binance.vision/api/v3/klines", params=params)
        r.raise_for_status()
        f = pd.DataFrame(r.json(), columns=["ts", "open", "high", "low", "close", "volume", "close_time", "quote_volume",
                                            "trades", "taker_buy_base", "taker_buy_quote", "ignore"])
        f = f[f.close_time < time.time() * 1000]  # closed bars only
        f = f[["ts", "open", "high", "low", "close", "volume", "quote_volume", "trades", "taker_buy_base"]].astype(float)
        return f.astype({"ts": "int64", "trades": "int64"})

    async def warm(self):
        for s in SYMBOLS:
            parts, after = [], None
            while sum(map(len, parts)) < BUFFER:
                page = await self._okx(s, "history-candles", after)
                if page.empty:
                    break
                parts.append(page)
                after = int(page.ts.min())
                await asyncio.sleep(.25)
            self.okx[s] = pd.concat(parts).drop_duplicates("ts").sort_values("ts").tail(BUFFER)
            start = int(self.okx[s].ts.min())
            b1 = await self._binance(s, start)
            b2 = await self._binance(s, int(b1.ts.max()) + MINUTE) if len(b1) else b1
            self.binance[s] = pd.concat([b1, b2]).drop_duplicates("ts").sort_values("ts").tail(BUFFER)

    async def refresh(self):
        for s in SYMBOLS:
            new = await self._okx(s, "candles", limit=5)
            self.okx[s] = pd.concat([self.okx[s], new]).drop_duplicates("ts", keep="last").sort_values("ts").tail(BUFFER)
            newb = await self._binance(s, limit=5)
            self.binance[s] = pd.concat([self.binance[s], newb]).drop_duplicates("ts", keep="last").sort_values("ts").tail(BUFFER)

    def rows(self, bar_ts):
        """Feature row of the bar that closed at the decision; None if that bar is missing."""
        feats = build(self.okx, self.binance)
        out = {}
        for s, f in feats.items():
            out[s] = f.loc[bar_ts].to_dict() if bar_ts in f.index else None
        return out

    async def trades(self, symbol):
        r = await self.client.get("https://www.okx.com/api/v5/market/trades", params={"instId": symbol, "limit": 500})
        r.raise_for_status()
        return r.json()["data"]


async def enter(db, feed, rowid, symbol, decision_ms, reference):
    await asyncio.sleep(max(0, decision_ms + ENTRY_WINDOW[1] + 700 - time.time() * 1000) / 1000)
    try:
        hit = first_trade(await feed.trades(symbol), decision_ms + ENTRY_WINDOW[0], decision_ms + ENTRY_WINDOW[1])
    except (httpx.HTTPError, KeyError, ValueError):
        db.execute("UPDATE decisions SET state='closed', outcome='VOID', result=0, void_reason='entry_fetch_failed' WHERE id=?", (rowid,))
        db.commit()
        return
    if hit is None:
        db.execute("UPDATE decisions SET state='closed', outcome='VOID', result=0, void_reason='no_entry_tick' WHERE id=?", (rowid,))
    elif abs(hit[1] / reference - 1) * 1e4 > MAX_SLIP_BP:
        db.execute("UPDATE decisions SET state='closed', outcome='VOID', result=0, entry_ms=?, entry=?, "
                   "void_reason='entry_slippage' WHERE id=?", (*hit, rowid))
    else:
        h = db.execute("SELECT horizon FROM decisions WHERE id=?", (rowid,)).fetchone()[0]
        db.execute("UPDATE decisions SET state='open', entry_ms=?, entry=?, expires_ms=? WHERE id=?",
                   (hit[0], hit[1], hit[0] + h * MINUTE, rowid))
    db.commit()


async def settle_due(db, feed):
    now = time.time() * 1000
    due = db.execute("SELECT id, symbol, action, entry, expires_ms FROM decisions WHERE state='open' AND expires_ms + ? < ?",
                     (SETTLE_WINDOW + 500, now)).fetchall()
    for rowid, symbol, direction, entry, expires in due:
        trades = await feed.trades(symbol)
        hit = first_trade(trades, expires, expires + SETTLE_WINDOW)
        oldest = min(int(t["ts"]) for t in trades) if trades else now
        if hit is None and oldest > expires:
            reason = "settlement_ticks_out_of_reach"  # service was late; recorded, never re-priced from candles
        else:
            reason = "no_settlement_tick"
        if hit is None:
            db.execute("UPDATE decisions SET state='closed', outcome='VOID', result=0, void_reason=? WHERE id=?", (reason, rowid))
        else:
            name, result = outcome(direction, entry, hit[1])
            db.execute("UPDATE decisions SET state='closed', exit_ms=?, exit=?, outcome=?, result=? WHERE id=?",
                       (*hit, name, result, rowid))
    db.commit()


def monitor(db, bundle):
    """Rolling quality of settled shadow contracts; a model that falls below break-even is demoted to HOLD."""
    rows = db.execute("SELECT outcome, result FROM decisions WHERE state='closed' AND model=? ORDER BY id DESC LIMIT 200",
                      (bundle["version"],)).fetchall()
    decisive = [r for o, r in rows if o in ("WIN", "LOSS")]
    wins = sum(r > 0 for r in decisive)
    status = bundle.get("status", "shadow")
    degraded = len(decisive) >= 100 and wins / len(decisive) < 1 / 1.85
    return {"settled": len(rows), "decisive": len(decisive), "wins": wins,
            "accuracy": wins / len(decisive) if decisive else None,
            "net_units": float(sum(r for _, r in rows)), "status": "degraded" if degraded else status}


async def run(root, bundle_path):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per request would flood the container log
    db = open_db(root)
    predictor = Predictor.load(bundle_path) if bundle_path and Path(bundle_path).is_file() else None
    bundle = predictor.bundle if predictor else {"version": None, "status": "absent"}
    # A restart loses the in-memory entry task; such contracts are void, never re-priced.
    db.execute("UPDATE decisions SET state='closed', outcome='VOID', result=0, void_reason='process_gap' WHERE state='queued'")
    set_meta(db, "service", {"started_ms": int(time.time() * 1000), "model": bundle.get("version"),
                             "status": bundle.get("status"), "evidence": bundle.get("evidence", {})})
    db.commit()
    async with httpx.AsyncClient(timeout=10) as client:
        feed = Feed(client)
        await feed.warm()
        LOG.info("warm: %s", {s: len(f) for s, f in feed.okx.items()})
        while True:
            bar_end = (int(time.time() * 1000) // MINUTE + 1) * MINUTE
            await asyncio.sleep(max(0, bar_end + 1200 - time.time() * 1000) / 1000)  # OKX confirms the bar ~1 s late
            try:
                await feed.refresh()
                await settle_due(db, feed)
                rows = feed.rows(bar_end - MINUTE)
                preds = {s: predictor.predict(r, s) for s, r in rows.items() if r} if predictor else {}
                quality = monitor(db, bundle) if predictor else {"status": "absent"}
                busy = db.execute("SELECT 1 FROM decisions WHERE state IN ('queued','open')").fetchone() is not None
                d = decide(preds, {s: r or {} for s, r in rows.items()}, quality["status"], busy)
                if not predictor:
                    d["reasons"].insert(0, "no model bundle is installed")
                decision_ms = int(time.time() * 1000)
                lag = decision_ms - bar_end
                if lag > 15_000:
                    d["reasons"].append(f"decision ready {lag} ms after the bar closed: stale")
                    d["action"] = "HOLD"
                b = d["best"] or {}
                reference = float(feed.okx[b["symbol"]].close.iloc[-1]) if b else None
                state = "queued" if d["action"] != "HOLD" else "hold"
                cur = db.execute("INSERT OR IGNORE INTO decisions(bar_ms, decision_ms, action, model, symbol, horizon, p_up, p_flat, ev, "
                                 "reference, detail, state) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                                 (bar_end, decision_ms, d["action"], bundle.get("version"), b.get("symbol"), b.get("horizon"),
                                  b.get("p_up"), b.get("p_flat"), b.get("ev"), reference,
                                  json.dumps({k: d[k] for k in ("reasons", "candidates", "paper_allowed")} |
                                             {"explanation": b.get("explanation")}, default=float), state))
                set_meta(db, "latest", {"bar_ms": bar_end, "decision_ms": decision_ms, "lag_ms": lag, "quality": quality, **d})
                set_meta(db, "heartbeat_ms", int(time.time() * 1000))
                db.commit()
                if state == "queued":
                    task = asyncio.create_task(enter(db, feed, cur.lastrowid, b["symbol"], decision_ms, reference))
                    TASKS.add(task)
                    task.add_done_callback(TASKS.discard)
            except (httpx.HTTPError, KeyError, ValueError) as exc:
                LOG.warning("minute %s skipped: %s", bar_end, exc)
                set_meta(db, "last_error", {"ms": int(time.time() * 1000), "error": str(exc)[:300]})
                db.commit()


if __name__ == "__main__":
    asyncio.run(run(os.environ.get("ATS_DATA_DIR", "/app/data"), os.environ.get("PREDICTIVE_BUNDLE")))
