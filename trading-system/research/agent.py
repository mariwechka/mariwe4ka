"""Autonomous review of the paper experiment in a separate Docker process.

The hourly review consumes forward observations and records daily and weekly evidence.
Legacy research-paper accounts and the book collection keep running in separate loops.
The automatic loop does not re-run the historical optimizer or create trading accounts.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from datetime import datetime, timezone

from sqlalchemy import text

from database.models import SnapshotRow
from research import challenge, forward, predictions, prospective
from research.market import OKXPublic
from research.runner import set_status
from research.virtual import accounts, now_ms

log = logging.getLogger("research.agent")
POLL_S = 15
KV_PREFIX = "research_"


class ResearchDB:
    """Database facade for the agent: kv writes limited to research_* keys."""

    def __init__(self, db):
        self._db = db

    def __getattr__(self, k):
        return getattr(self._db, k)

    async def kv_set(self, key: str, value) -> None:
        if not key.startswith(KV_PREFIX):
            raise PermissionError(f"research agent may not write '{key}'")
        await self._db.kv_set(key, value)


async def research_cycle(db) -> None:
    await set_status(db, state="reviewing forward evidence")
    evidence = await prospective.review(db, now_ms())
    await db.kv_set(prospective.STATUS_KEY, evidence)
    await prune(db)
    await set_status(db, state=evidence["state"], error=None, last_review_ms=evidence["checked_ms"])


async def prune(db) -> None:
    """Resource limit: keep 60 days of order-book snapshots."""
    from sqlalchemy import delete
    cutoff = int((time.time() - 60 * 86400) * 1000)
    async with db.session() as s, s.begin():
        await s.execute(delete(SnapshotRow).where(SnapshotRow.ts < cutoff))


async def live_loop(settings, db) -> None:
    root = settings.data_dir
    mkt = OKXPublic(root)
    last_resolve = 0.0
    try:
        while True:
            t = time.time()
            for acc in await accounts(db, "forward"):
                try:
                    await forward.step(db, mkt, acc, root, on_signal=lambda a, tg, px, msg: challenge.note_signal(db, a, tg, px, msg))
                except Exception as e:
                    log.exception("forward step failed")
                    await _err(db, acc.id, e)
            for acc in await accounts(db, "challenge"):
                try:
                    await challenge.step(db, mkt, acc, root, settings)
                except Exception as e:
                    log.exception("challenge step failed")
                    await _err(db, acc.id, e)
            if time.time() - last_resolve > 300:
                last_resolve = time.time()
                await predictions.resolve(db, root, mkt.dl)
            await db.kv_set("research_live_status", {"heartbeat": datetime.now(timezone.utc).isoformat(), "cycle_s": time.time() - t})
            await asyncio.sleep(max(1.0, POLL_S - (time.time() - t)))
    finally:
        await mkt.close()


async def _err(db, account_id: int, e: Exception) -> None:
    from research.virtual import event
    await event(db, account_id, "error", {"error": repr(e)[:300]})


async def book_loop(settings, db) -> None:
    """Order-book snapshots every 30 s for the liquidity / spread / imbalance studies."""
    from research.collect_book import collect
    symbols = [x.strip() for x in settings.research_symbols.split(",") if x.strip()]
    while True:
        try:
            await collect(db, symbols, minutes=60, interval=30.0)
        except Exception:
            log.exception("book collector failed")
            await asyncio.sleep(60)


async def research_loop(db, lease) -> None:
    while True:
        if db.is_pg:
            await lease.execute(text("SELECT 1"))
            await lease.commit()
        try:
            await research_cycle(db)
        except Exception as e:
            log.exception("research cycle failed")
            await set_status(db, state="error", error=repr(e)[:300])
        await asyncio.sleep(3600)


async def run(settings, raw_db) -> None:
    db = ResearchDB(raw_db)
    async with raw_db.engine.connect() as lease:
        if raw_db.is_pg and not await lease.scalar(text("SELECT pg_try_advisory_lock(724122)")):
            raise RuntimeError("another research worker holds the database lease")
        await lease.commit()
        try:
            await set_status(db, state="starting", pid=os.getpid(), agent="prospective-v1")
            await asyncio.gather(research_loop(db, lease), live_loop(settings, db), book_loop(settings, db))
        finally:
            if raw_db.is_pg and not lease.invalidated:
                await lease.execute(text("SELECT pg_advisory_unlock(724122)"))
