"""Record top-of-book snapshots from OKX's public WebSocket at a fixed cadence, for the order-book study.
python -m research.collect_book <minutes> [interval_s]   (writes to DATABASE_URL's market_snapshots)"""
from __future__ import annotations

import asyncio
import sys
import time

from core.config import get_settings
from database.models import SnapshotRow
from database.session import Database
from exchange_adapters.ccxt_adapter import CCXTAdapter


async def collect(db: Database, symbols: list[str], minutes: float, interval: float = 1.0) -> int:
    latest: dict = {}
    a = CCXTAdapter("okx", use_env_proxy=get_settings().use_env_proxy)

    async def watch(sym):
        async for s in a.watch_snapshots(sym):
            latest[sym] = s

    tasks = [asyncio.create_task(watch(s)) for s in symbols]
    n, end = 0, time.time() + minutes * 60
    try:
        while time.time() < end:
            await asyncio.sleep(interval)
            rows = [SnapshotRow(symbol=s.symbol, ts=int(time.time() * 1000), bid=s.bid, ask=s.ask, spread_bps=s.spread_bps,
                                imbalance=s.imbalance, bid_depth=s.bid_depth, ask_depth=s.ask_depth) for s in latest.values()]
            async with db.session() as ses, ses.begin():
                ses.add_all(rows)
            n += len(rows)
    finally:
        for t in tasks:
            t.cancel()
        await a.close()
    return n


if __name__ == "__main__":
    s = get_settings()
    db = Database(s.database_url)
    syms = s.research_symbols.split(",")
    print(asyncio.run(collect(db, syms, float(sys.argv[1]), float(sys.argv[2]) if len(sys.argv) > 2 else 1.0)), "snapshots")
