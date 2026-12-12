"""Stage 41 addendum: OKX Event Contracts (Up/Down 5 and 15 min) public data archive.

Public endpoints only, no keys. OKX keeps contract prices (candles, trades) for about two days and settled markets for
about five weeks, so prices are archived as they appear; nothing is reconstructed or interpolated.

  python -m research.predictive.ec41 backfill DB     markets as far back as served, prices still served
  python -m research.predictive.ec41 collect DB      loop: live order books every 5 s, markets and prices every minute
"""
import json
import sqlite3
import sys
import time

import httpx

BASE = "https://www.okx.com"
SERIES = [f"{s}-UPDOWN-{f}" for s in ("BTC", "ETH", "SOL") for f in ("5MIN", "15MIN")]
DDL = """
CREATE TABLE IF NOT EXISTS markets(inst TEXT PRIMARY KEY, series TEXT NOT NULL, list_ms INTEGER, exp_ms INTEGER NOT NULL,
  fix_ms INTEGER, strike REAL, settle REAL, outcome TEXT, state TEXT, disputed INTEGER, prices_fetched INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS candles(inst TEXT NOT NULL, ts INTEGER NOT NULL, o REAL, h REAL, l REAL, c REAL, vol REAL,
  PRIMARY KEY(inst, ts));
CREATE TABLE IF NOT EXISTS trades(inst TEXT NOT NULL, trade_id INTEGER NOT NULL, ts INTEGER NOT NULL, px REAL, sz REAL,
  side TEXT, PRIMARY KEY(inst, trade_id));
CREATE TABLE IF NOT EXISTS books(inst TEXT NOT NULL, ts INTEGER NOT NULL, recv_ms INTEGER NOT NULL, bid REAL, bid_sz REAL,
  ask REAL, ask_sz REAL, levels TEXT NOT NULL, PRIMARY KEY(inst, ts));
CREATE TABLE IF NOT EXISTS series(id TEXT PRIMARY KEY, doc TEXT NOT NULL, seen_ms INTEGER NOT NULL);
"""


class Api:
    def __init__(self):
        self.c = httpx.Client(timeout=15, headers={"User-Agent": "ats-research/41"})

    def get(self, path, **q):
        for attempt in range(5):
            try:
                r = self.c.get(BASE + path, params=q)
            except httpx.HTTPError:
                time.sleep(2 ** attempt)
                continue
            if r.status_code == 429:
                time.sleep(1 + attempt)
                continue
            body = r.json()
            if body.get("code") == "0":
                return body["data"]
            if body.get("code") == "51001":  # instrument no longer served
                return []
            raise RuntimeError(f"{path} {q}: {body.get('code')} {body.get('msg')}")
        raise RuntimeError(f"{path} {q}: retries exhausted")


def open_db(path):
    db = sqlite3.connect(path, timeout=30)
    db.executescript(DDL)
    return db


def _f(x):
    return float(x) if x not in ("", None) else None


def upsert_markets(db, rows):
    db.executemany("""INSERT INTO markets(inst,series,list_ms,exp_ms,fix_ms,strike,settle,outcome,state,disputed)
        VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(inst) DO UPDATE SET fix_ms=excluded.fix_ms, strike=excluded.strike,
        settle=excluded.settle, outcome=excluded.outcome, state=excluded.state, disputed=excluded.disputed""",
                   [(m["instId"] or m["eventId"], m["seriesId"], int(m["listTime"] or 0), int(m["expTime"]), int(m["fixTime"] or 0) or None,
                     _f(m["floorStrike"]), _f(m["settleValue"]), m["outcome"], m["state"], int(bool(m["disputed"])))
                    for m in rows if m.get("instId") or m.get("eventId")])  # older markets carry only the eventId


def sync_markets(api, db, series, pages=1):
    """Newest `pages` pages of expired markets plus the live/preopen ones; pages=None walks back until empty."""
    upsert_markets(db, api.get("/api/v5/public/event-contract/markets", seriesId=series))
    after, n = None, 0
    while pages is None or n < pages:
        q = {"seriesId": series, "state": "expired"} | ({"after": after} if after else {})
        rows = api.get("/api/v5/public/event-contract/markets", **q)
        if not rows:
            break
        upsert_markets(db, rows)
        after, n = rows[-1]["expTime"], n + 1
        time.sleep(.25)
    db.commit()
    return n


def fetch_prices(api, db, inst):
    """All 1m candles and all trades of one expired contract (OKX serves them for about two days)."""
    candles = api.get("/api/v5/market/history-candles", instId=inst, bar="1m", limit=100)
    db.executemany("INSERT OR IGNORE INTO candles VALUES(?,?,?,?,?,?,?)",
                   [(inst, int(c[0]), *map(float, c[1:6])) for c in candles])
    after = None
    while True:
        rows = api.get("/api/v5/market/history-trades", instId=inst, type=1, limit=100, **({"after": after} if after else {}))
        db.executemany("INSERT OR IGNORE INTO trades VALUES(?,?,?,?,?,?)",
                       [(inst, int(t["tradeId"]), int(t["ts"]), float(t["px"]), float(t["sz"]), t["side"]) for t in rows])
        if len(rows) < 100:
            break
        after = rows[-1]["tradeId"]
        time.sleep(.1)
    served = bool(candles)
    db.execute("UPDATE markets SET prices_fetched=? WHERE inst=?", (1 if served else -1, inst))
    db.commit()
    return served


def sync_prices(api, db, now_ms, max_age_ms=3 * 86_400_000):
    todo = [r[0] for r in db.execute("""SELECT inst FROM markets WHERE prices_fetched=0 AND state='expired'
        AND exp_ms<? AND exp_ms>? ORDER BY exp_ms DESC""", (now_ms - 60_000, now_ms - max_age_ms))]
    for inst in todo:
        fetch_prices(api, db, inst)
        time.sleep(.15)
    return len(todo)


def snap_books(api, db):
    live = [r[0] for r in db.execute("SELECT inst FROM markets WHERE state='live'")]
    for inst in live:
        rows = api.get("/api/v5/market/books", instId=inst, sz=5)
        if not rows:
            continue
        b = rows[0]
        bid, ask = (b["bids"] or [[None, None]])[0], (b["asks"] or [[None, None]])[0]
        db.execute("INSERT OR IGNORE INTO books VALUES(?,?,?,?,?,?,?,?)",
                   (inst, int(b["ts"]), int(time.time() * 1000), _f(bid[0]), _f(bid[1]), _f(ask[0]), _f(ask[1]),
                    json.dumps({"bids": b["bids"], "asks": b["asks"]})))
    db.commit()
    return len(live)


def save_series(api, db):
    now = int(time.time() * 1000)
    db.executemany("INSERT INTO series VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET doc=excluded.doc, seen_ms=excluded.seen_ms",
                   [(s["seriesId"], json.dumps(s), now) for s in api.get("/api/v5/public/event-contract/series")])
    db.commit()


def backfill(path):
    api, db = Api(), open_db(path)
    save_series(api, db)
    for s in SERIES:
        print(s, "pages", sync_markets(api, db, s, pages=None), flush=True)
    print("prices", sync_prices(api, db, int(time.time() * 1000)), flush=True)


def collect(path):
    api, db = Api(), open_db(path)
    last_sync = 0
    while True:
        now = time.time()
        try:
            if now - last_sync >= 60:
                for s in SERIES:
                    sync_markets(api, db, s, pages=1)
                sync_prices(api, db, int(now * 1000))
                last_sync = now
            snap_books(api, db)
        except (RuntimeError, sqlite3.Error, httpx.HTTPError, ValueError) as exc:  # a gap is recorded as missing rows
            print(time.strftime("%H:%M:%S"), "error:", exc, flush=True)
        time.sleep(max(0., 5 - (time.time() - now)))


if __name__ == "__main__":
    {"backfill": backfill, "collect": collect}[sys.argv[1]](sys.argv[2])
