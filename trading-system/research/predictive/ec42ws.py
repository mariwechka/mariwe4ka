"""Stage 42: WebSocket archive of OKX Event Contracts (Up/Down 5 and 15 min) with receive times.

Public channels only, no keys: books5 and trades of every listed contract, index-tickers of BTC/ETH/SOL. Each row keeps
the exchange time and the local receive time, so later studies only use what had arrived by the decision time.
Contract metadata and outcomes stay in the ec41 archive. Nothing is interpolated: a gap stays a gap.

  python -m research.predictive.ec42ws DB
"""
import asyncio
import json
import sqlite3
import sys
import time

import httpx
import websockets

from research.predictive.ec41 import SERIES
from research.predictive.protocol42 import PROTOCOL, VERSION

WS = "wss://ws.okx.com:443/ws/v5/public"
REST = "https://www.okx.com/api/v5/public/event-contract/markets"
INDEX = ("BTC-USDT", "ETH-USDT", "SOL-USDT")
DDL = """
CREATE TABLE IF NOT EXISTS index_ticks(symbol TEXT NOT NULL, ts INTEGER NOT NULL, recv_ms INTEGER NOT NULL, px REAL NOT NULL);
CREATE INDEX IF NOT EXISTS index_ticks_sym_ts ON index_ticks(symbol, ts);
CREATE TABLE IF NOT EXISTS books(inst TEXT NOT NULL, ts INTEGER NOT NULL, recv_ms INTEGER NOT NULL, seq INTEGER,
  bid REAL, bid_sz REAL, ask REAL, ask_sz REAL, bids TEXT NOT NULL, asks TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS books_inst_recv ON books(inst, recv_ms);
CREATE TABLE IF NOT EXISTS trades(inst TEXT NOT NULL, trade_id INTEGER NOT NULL, ts INTEGER NOT NULL, recv_ms INTEGER NOT NULL,
  px REAL, sz REAL, side TEXT, PRIMARY KEY(inst, trade_id));
CREATE TABLE IF NOT EXISTS contracts(inst TEXT PRIMARY KEY, series TEXT NOT NULL, exp_ms INTEGER NOT NULL,
  first_seen_ms INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sessions(connect_ms INTEGER PRIMARY KEY, alive_ms INTEGER NOT NULL);
"""


def now_ms():
    return int(time.time() * 1000)


class Store:
    def __init__(self, path):
        self.db = sqlite3.connect(path, timeout=30)
        self.db.executescript(DDL)
        self.db.execute("INSERT OR REPLACE INTO meta VALUES('rules', ?)",
                        (json.dumps({"protocol": VERSION, **PROTOCOL["rules_version"], "fees": PROTOCOL["fees"]}),))
        self.q = {"reconnects": 0, "duplicates": 0, "out_of_order": 0, "seq_gaps": 0, "messages": 0, "errors": 0,
                  "started_ms": now_ms()}
        self.last = {}  # inst/symbol -> (ts, seq)
        self.db.commit()

    def check(self, key, ts, seq=None):
        prev = self.last.get(key)
        if prev:
            if seq is not None and prev[1] is not None:
                if seq == prev[1]:
                    self.q["duplicates"] += 1
                    return False
                if seq < prev[1]:
                    self.q["out_of_order"] += 1
            elif ts < prev[0]:
                self.q["out_of_order"] += 1
        self.last[key] = (ts, seq)
        return True

    def handle(self, msg, recv):
        arg, data = msg.get("arg", {}), msg.get("data") or []
        ch = arg.get("channel")
        self.q["messages"] += 1
        for d in data:
            if ch == "index-tickers":
                ts = int(d["ts"])
                if self.check(d["instId"], ts):
                    self.db.execute("INSERT INTO index_ticks VALUES(?,?,?,?)", (d["instId"], ts, recv, float(d["idxPx"])))
            elif ch == "books5":
                ts, seq = int(d["ts"]), d.get("seqId")
                if not self.check(arg["instId"], ts, seq):
                    continue
                b, a = d.get("bids") or [], d.get("asks") or []
                self.db.execute("INSERT INTO books VALUES(?,?,?,?,?,?,?,?,?,?)",
                                (arg["instId"], ts, recv, seq, float(b[0][0]) if b else None, float(b[0][1]) if b else None,
                                 float(a[0][0]) if a else None, float(a[0][1]) if a else None,
                                 json.dumps([x[:2] for x in b]), json.dumps([x[:2] for x in a])))
            elif ch == "trades":
                self.db.execute("INSERT OR IGNORE INTO trades VALUES(?,?,?,?,?,?,?)",
                                (d["instId"], int(d["tradeId"]), int(d["ts"]), recv, float(d["px"]), float(d["sz"]),
                                 d["side"]))

    def session(self):
        self.sid = now_ms()
        self.db.execute("INSERT INTO sessions VALUES(?,?)", (self.sid, self.sid))
        self.last = {}

    def flush(self):
        if getattr(self, "sid", None):
            self.db.execute("UPDATE sessions SET alive_ms=? WHERE connect_ms=?", (now_ms(), self.sid))
        self.db.execute("INSERT OR REPLACE INTO meta VALUES('quality', ?)", (json.dumps(self.q | {"at_ms": now_ms()}),))
        self.db.commit()


def listed(client):
    """Contracts currently live for the six Up/Down series."""
    out = {}
    for s in SERIES:
        r = client.get(REST, params={"seriesId": s}).json()
        for m in r.get("data") or []:
            if m.get("instId") and m["state"] == "live":  # preopen contracts reject WS subscriptions (60018)
                out[m["instId"]] = (s, int(m["expTime"]))
        time.sleep(.25)
    return out


async def run(path):
    store = Store(path)
    client = httpx.Client(timeout=15, headers={"User-Agent": "ats-research/42"})
    backoff = 1
    while True:
        try:
            async with websockets.connect(WS, ping_interval=20, ping_timeout=20, max_size=2 ** 22) as ws:
                store.session()  # books received in this session stay current until it ends
                await ws.send(json.dumps({"op": "subscribe", "args": [{"channel": "index-tickers", "instId": s}
                                                                      for s in INDEX]}))
                subscribed, refreshed, flushed = set(), 0., time.time()
                backoff = 1
                while True:
                    if time.time() - refreshed > 20:
                        cur = await asyncio.to_thread(listed, client)
                        t = now_ms()
                        for inst, (s, exp) in cur.items():
                            store.db.execute("INSERT OR IGNORE INTO contracts VALUES(?,?,?,?)", (inst, s, exp, t))
                        new, gone = set(cur) - subscribed, {i for i in subscribed if i not in cur}
                        if new:
                            await ws.send(json.dumps({"op": "subscribe", "args": [{"channel": c, "instId": i} for i in new
                                                                                  for c in ("books5", "trades")]}))
                        if gone:
                            await ws.send(json.dumps({"op": "unsubscribe", "args": [{"channel": c, "instId": i}
                                                                                    for i in gone for c in ("books5", "trades")]}))
                        subscribed = (subscribed | new) - gone
                        refreshed = time.time()
                    try:
                        raw = await asyncio.wait_for(ws.recv(), 5)
                    except asyncio.TimeoutError:
                        continue
                    recv = now_ms()
                    msg = json.loads(raw)
                    if "data" in msg:
                        store.handle(msg, recv)
                    elif msg.get("event") == "error" and msg.get("code") != "60035":  # unsubscribing an expired contract
                        store.q["errors"] += 1
                        print(time.strftime("%H:%M:%S"), "ws error", msg.get("code"), msg.get("msg"), flush=True)
                    if time.time() - flushed >= 1:
                        store.flush()
                        flushed = time.time()
        except (OSError, websockets.WebSocketException, httpx.HTTPError, ValueError) as exc:
            store.q["reconnects"] += 1
            store.flush()
            print(time.strftime("%H:%M:%S"), "reconnect:", exc, flush=True)
            await asyncio.sleep(min(backoff, 60))
            backoff *= 2


if __name__ == "__main__":
    asyncio.run(run(sys.argv[1]))
