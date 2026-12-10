"""Autonomous research agent (python -m backend.main research). Two concurrent loops:

research loop (hourly):  1 collect data -> 2 data quality -> 3 hypotheses into the registry (hash-deduplicated)
  -> 4 run the highest-priority queued ones on history -> 5 costs are part of every simulation
  -> 6 independent validation (research/engine.py, unchanged criteria) -> 7 start forward tests for candidates
  -> 8 analyse (forecast quality, forward verdicts, alt-data study, reachability) -> 9 report -> 10 sleep, repeat.
live loop (every POLL_S): forward tests + challenge profiles on the live OKX book, forecast resolution.

The agent can write ONLY research tables and kv keys starting with "research_" (ResearchDB). It has no
access to risk limits, validation criteria (module constants), live permission or exchange keys.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from database.models import ResearchExperiment, SnapshotRow
from research import alt_data, challenge, forward, orderbook, predictions, registry, report, small_capital
from research.data import Downloader, quality
from research.market import OKXPublic
from research.runner import STATUS_KEY, run_batch, set_status
from research.virtual import accounts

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


async def _data(settings, db, root, symbols, tfs) -> dict:
    dl = Downloader(root)
    q = {}
    try:
        for tf in tfs:
            for sym in symbols:
                df = await dl.update(sym, tf)
                q[f"{sym} {tf}"] = quality(df, tf)
                await set_status(db, current=f"data {sym} {tf}")
        first = not (await db.kv_get("research_alt_sources"))
        await alt_data.collect(dl, root, symbols, pages=40 if first else 3)
        await db.kv_set("research_alt_sources", await alt_data.audit(dl, root))
    finally:
        await dl.close()
    bad = {k: v for k, v in q.items() if v.get("gaps") or v.get("bad_ohlc")}
    await db.kv_set("research_data_quality", {"checked": len(q), "problems": bad, "at": datetime.now(timezone.utc).isoformat()})
    return bad


async def research_cycle(settings, db) -> None:
    root = settings.data_dir
    symbols = [x.strip() for x in settings.research_symbols.split(",") if x.strip()]
    tfs = [x.strip() for x in settings.research_timeframes.split(",") if x.strip()]
    await set_status(db, state="collecting data")
    bad = await _data(settings, db, root, symbols, tfs)
    await set_status(db, state="hypotheses")
    added = await registry.sync(db, root, symbols, tfs)
    batch = [h for h in await registry.next_batch(db, settings.research_max_jobs_per_cycle)
             if f"{h.spec['symbol']} {h.spec['tf']}" not in bad]          # never test on damaged data
    if batch:
        await set_status(db, state="testing hypotheses", queued_added=added, batch=[h.hash[:10] for h in batch])
        jobs = [(h.spec["strategy"], h.spec["symbol"], h.spec["tf"]) for h in batch]
        await run_batch(db, root, jobs, settings.research_trials, settings.research_workers, ensembles=False)
        async with db.session() as s:
            last = {(r.strategy, r.symbol, r.timeframe): r.id for r in (await s.execute(
                select(ResearchExperiment).order_by(ResearchExperiment.id))).scalars()}
        await registry.mark(db, [h.hash for h in batch], "done",
                            {h.hash: str(last.get((h.spec["strategy"], h.spec["symbol"], h.spec["tf"]), "")) for h in batch})
    await set_status(db, state="analysis")
    mkt = OKXPublic(root)
    try:
        started = await forward.ensure(db, mkt, root)
    finally:
        await mkt.close()
    await forward.review(db)
    last_ml = (await db.kv_get(STATUS_KEY, {}) or {}).get("last_ml_study")
    if not last_ml or datetime.fromisoformat(last_ml) < datetime.now(timezone.utc) - timedelta(days=settings.research_refresh_days):
        from research import ml_study
        await set_status(db, state="ml_study")
        await db.kv_set("research_ml_study", await asyncio.to_thread(ml_study.run_all, root, symbols[:3], ["15m", "1h", "4h"]))
        await set_status(db, last_ml_study=datetime.now(timezone.utc).isoformat())
    await db.kv_set("research_orderbook_study", await orderbook.study(db))
    await db.kv_set("research_small_capital", await small_capital.study(symbols))
    await db.kv_set("research_hypotheses", await registry.counts(db))
    await db.kv_set("research_alt_study", await asyncio.to_thread(alt_data.study, root, symbols))
    await db.kv_set("research_predictions", await predictions.metrics(db))
    await db.kv_set("research_reachability", await reachability(db, root))
    await prune(db)
    path = await report.write(db, root)
    await set_status(db, state="sleeping", last_report=str(path), forward_started=started)


async def reachability(db, root: str) -> dict:
    mkt = OKXPublic(root)
    try:
        return await _reachability(db, root, mkt)
    finally:
        await mkt.close()


async def _reachability(db, root: str, mkt: OKXPublic) -> dict:
    """>= 10 000 bootstrap paths per scenario from the forward candidates' OOS trades (and forward trades once >= 30)."""
    from research.virtual import accounts as accs
    from database.models import VirtualTrade
    sources = {}
    fw = await accs(db, "forward", status=None)
    async with db.session() as s:
        for a in fw:
            exp = await s.get(ResearchExperiment, a.experiment_id)
            src = await asyncio.to_thread(small_capital.candidate_trades, exp, root)
            ins = await mkt.instrument(exp.symbol, exp.market)
            book = await mkt.book(exp.symbol, exp.market, 1)
            src["min_notional"] = ins.min_qty * book["asks"][0][0]
            sources[f"#{exp.id} {exp.strategy} {exp.symbol} {exp.timeframe} (historical OOS)"] = src
            done = (await s.execute(select(VirtualTrade).where(VirtualTrade.account_id == a.id, VirtualTrade.exit_ts.is_not(None)))).scalars().all()
            if len(done) >= 30:
                import numpy as np
                rets = np.array([t.detail.get("ret", 0.0) for t in done])
                days = (time.time() - a.started_at.timestamp()) / 86400
                sources[f"#{exp.id} forward trades"] = {**src, "rets": rets, "per_day": len(done) / days}
    ch = {a.profile: a for a in await accs(db, "challenge", status=None)}
    profiles = {p: {"risk": a.config["limits"]["max_risk_per_trade"], "max_position_pct": a.config["limits"]["max_position_pct"],
                    "max_drawdown": a.config["limits"]["max_drawdown"]} for p, a in ch.items() if a.config.get("trades")}
    if not sources or not profiles:
        return {"rows": [], "note": "no forward candidates or challenge profiles yet"}
    rows = await asyncio.to_thread(small_capital.scenario_table, sources, profiles, 10000)
    return {"rows": rows, "paths_per_scenario": 10000,
            "note": "bootstrap of historical out-of-sample trades of REJECTED candidates; assumes the future resembles that period. "
                    "Zero hits in 10 000 paths is not proof of zero probability (95% upper bound 0.03% for that model).",
            "generated": datetime.now(timezone.utc).isoformat()}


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
        await challenge.ensure(db, settings)
        await forward.ensure(db, mkt, root)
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


async def research_loop(settings, db) -> None:
    while True:
        try:
            await research_cycle(settings, db)
        except Exception as e:
            log.exception("research cycle failed")
            await set_status(db, state="error", error=repr(e)[:300])
        await asyncio.sleep(3600)


async def run(settings, raw_db) -> None:
    db = ResearchDB(raw_db)
    await set_status(db, state="starting", pid=os.getpid(), agent="stage19")
    await asyncio.gather(research_loop(settings, db), live_loop(settings, db), book_loop(settings, db))
