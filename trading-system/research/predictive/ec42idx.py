"""Stage 42: archive of OKX 1-second index candles (the Event Contracts settlement source), resumable.

  python -m research.predictive.ec42idx DB START_MS [END_MS|now] [SYMBOL]   # END_MS defaults to now - 2 min; repeats are cheap

Only confirmed candles (confirm=1) are stored; a missing second stays missing.
"""
import sqlite3
import sys
import time

import httpx

SYMBOLS = ("BTC-USDT", "ETH-USDT", "SOL-USDT")
URL = "https://www.okx.com/api/v5/market/history-index-candles"


def open_db(path):
    db = sqlite3.connect(path, timeout=30)
    db.execute("CREATE TABLE IF NOT EXISTS index_1s(symbol TEXT NOT NULL, ts INTEGER NOT NULL, c REAL NOT NULL, "
               "PRIMARY KEY(symbol, ts)) WITHOUT ROWID")
    return db


def sync(db, client, symbol, start, end, pause=.2):
    """Walk backwards from `end` in pages of 100 s until `start` or until rows already stored."""
    have = {r[0] for r in db.execute("SELECT ts FROM index_1s WHERE symbol=? AND ts BETWEEN ? AND ?", (symbol, start, end))}
    cursor, added = end + 1000, 0
    while cursor > start:
        if all(t in have for t in range(max(start, cursor - 100_000), cursor, 1000)):
            cursor -= 100_000
            continue
        for attempt in range(6):
            try:
                r = client.get(URL, params={"instId": symbol, "bar": "1s", "after": str(cursor), "limit": "100"}).json()
            except httpx.HTTPError:
                r = {"code": "net"}
            if r.get("code") == "0":
                break
            time.sleep(2 ** attempt)
        else:
            raise RuntimeError(f"{symbol} {cursor}: {r}")
        rows = [(symbol, int(x[0]), float(x[4])) for x in r["data"] if x[-1] == "1" and int(x[0]) >= start]
        db.executemany("INSERT OR IGNORE INTO index_1s VALUES(?,?,?)", rows)
        db.commit()
        added += len(rows)
        cursor = min(int(x[0]) for x in r["data"]) if r["data"] else cursor - 100_000
        time.sleep(pause)
    return added


if __name__ == "__main__":
    path, start = sys.argv[1], int(sys.argv[2])
    end = int(sys.argv[3]) if len(sys.argv) > 3 and sys.argv[3] != "now" else int(time.time() * 1000) - 120_000
    db = open_db(path)
    client = httpx.Client(timeout=15, headers={"User-Agent": "ats-research/42"})
    for s in sys.argv[4:] or SYMBOLS:
        print(s, sync(db, client, s, start, end), flush=True)
