"""Research orchestration: batches of experiments in worker processes, persistence, multiple-testing
control, reports, and the 24/7 research loop (python -m backend.main research).

The research process NEVER changes what the trading worker does: it only writes experiments.
A passed experiment becomes tradable only after the user approves it in the panel (password re-check).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
from sqlalchemy import func, select

from database.models import ResearchExperiment, ResearchTrial
from database.session import Database
from research import stats
from research.data import Downloader, load
from research.engine import Experiment
from research.strategies import SPECS

log = logging.getLogger("research.runner")
STATUS_KEY = "research_status"


def _job(args: tuple) -> dict:
    strategy, symbol, tf, root, n_trials, n_before, components = args
    df = load(root, symbol, tf)
    if len(df) < 3000:
        return {"strategy": strategy, "symbol": symbol, "tf": tf, "status": "skipped", "reasons": [f"only {len(df)} bars"]}
    try:
        return Experiment(strategy, symbol, tf, df, n_trials=n_trials, components=components).execute(n_before)
    except Exception as e:  # one broken experiment must not stop the batch
        log.exception("experiment failed")
        return {"strategy": strategy, "symbol": symbol, "tf": tf, "status": "error", "reasons": [repr(e)[:300]]}


async def total_trials(db: Database) -> int:
    async with db.session() as s:
        return int((await s.execute(select(func.coalesce(func.sum(ResearchExperiment.n_trials), 0)))).scalar())


async def save(db: Database, r: dict) -> int:
    trials = r.pop("trials", [])
    async with db.session() as s, s.begin():
        row = ResearchExperiment(strategy=r["strategy"], symbol=r["symbol"], timeframe=r["tf"], market=r.get("market", "swap"),
                                 status=r["status"], stage=r.get("stage", ""), n_trials=r.get("n_trials", 0),
                                 params=r.get("params", {}), reasons=r.get("reasons", []), duration_s=r.get("duration_s", 0.0),
                                 result=json.loads(json.dumps({k: v for k, v in r.items() if k not in ("params", "reasons")},
                                                              default=_jsonable)))
        s.add(row)
        await s.flush()
        s.add_all([ResearchTrial(experiment_id=row.id, number=t["number"], params=t["params"], score=float(t["score"]),
                                 dev=json.loads(json.dumps(t["dev"], default=_jsonable))) for t in trials])
        return row.id


def _jsonable(o):
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.floating,)):
        return None if not np.isfinite(o) else float(o)
    if isinstance(o, np.ndarray):
        return o.tolist()
    return str(o)


async def set_status(db: Database, **kw) -> None:
    cur = await db.kv_get(STATUS_KEY, {}) or {}
    cur.update(kw, heartbeat=datetime.now(timezone.utc).isoformat())
    await db.kv_set(STATUS_KEY, cur)


async def apply_holm(db: Database) -> None:
    """Family-wise error control over every experiment that reached the independent stage, ever."""
    async with db.session() as s, s.begin():
        rows = (await s.execute(select(ResearchExperiment).where(ResearchExperiment.stage == "independent"))).scalars().all()
        if not rows:
            return
        ps = [(r.result.get("checks", {}).get("bootstrap") or {}).get("p", 1.0) for r in rows]
        keep = stats.holm(ps)
        for r, ok, p in zip(rows, keep, ps):
            if r.status == "passed" and not ok:
                r.status = "rejected"
                r.reasons = [*r.reasons, f"not significant after Holm correction over {len(rows)} independent tests (p={p:.4f})"]


async def run_batch(db: Database, root: str, jobs: list[tuple[str, str, str]], n_trials: int, workers: int,
                    ensembles: bool = True) -> list[int]:
    n_before = await total_trials(db) + len(jobs) * n_trials  # conservative: count the whole batch up front
    ids: list[int] = []
    done = 0
    await set_status(db, state="running", batch_total=len(jobs), batch_done=0, started=datetime.now(timezone.utc).isoformat())
    loop = asyncio.get_running_loop()
    results: list[dict] = []
    with ProcessPoolExecutor(max_workers=workers) as ex:
        futs = [loop.run_in_executor(ex, _job, (s, sym, tf, root, n_trials, n_before, None)) for s, sym, tf in jobs]
        for fut in asyncio.as_completed(futs):
            r = await fut
            done += 1
            if r["status"] != "skipped":
                results.append({k: r.get(k) for k in ("strategy", "symbol", "tf", "params", "trials", "status")})
                ids.append(await save(db, r))
            await set_status(db, batch_done=done, current=f"{r['strategy']} {r['symbol']} {r['tf']}: {r['status']}")
        if ensembles:
            ens_jobs = []
            for sym, tf in sorted({(r["symbol"], r["tf"]) for r in results}):
                # members chosen by DEVELOPMENT score only, params frozen -> the ensemble's OOS stays untouched
                mem = sorted([r for r in results if r["symbol"] == sym and r["tf"] == tf and r.get("trials")],
                             key=lambda r: -max(t["score"] for t in r["trials"]))[:3]
                if len(mem) >= 2:
                    comps = [(m["strategy"], {k: v for k, v in m["params"].items() if k not in ("side",)}) for m in mem]
                    ens_jobs.append(("ensemble", sym, tf, root, max(20, n_trials // 4), n_before, comps))
            futs = [loop.run_in_executor(ex, _job, j) for j in ens_jobs]
            for fut in asyncio.as_completed(futs):
                r = await fut
                if r["status"] != "skipped":
                    ids.append(await save(db, r))
                await set_status(db, current=f"ensemble {r['symbol']} {r['tf']}: {r['status']}")
    await apply_holm(db)
    await set_status(db, state="idle", last_batch_finished=datetime.now(timezone.utc).isoformat())
    return ids


async def summary(db: Database) -> dict:
    async with db.session() as s:
        rows = (await s.execute(select(ResearchExperiment))).scalars().all()
    by_status: dict[str, int] = {}
    by_strategy: dict[str, dict] = {}
    for r in rows:
        by_status[r.status] = by_status.get(r.status, 0) + 1
        d = by_strategy.setdefault(r.strategy, {"experiments": 0, "passed": 0, "reached_holdout": 0, "best_val_return": None})
        d["experiments"] += 1
        d["passed"] += r.status == "passed"
        d["reached_holdout"] += r.stage == "independent"
        v = (r.result.get("validation") or {}).get("total_return")
        if v is not None and (d["best_val_return"] is None or v > d["best_val_return"]):
            d["best_val_return"] = v
    return {"experiments": len(rows), "trials": sum(r.n_trials for r in rows), "by_status": by_status, "by_strategy": by_strategy}


def plan(symbols: list[str], tfs: list[str], strategies: list[str] | None = None) -> list[tuple[str, str, str]]:
    return [(s, sym, tf) for tf in tfs for sym in symbols for s in (strategies or list(SPECS))]


async def due_jobs(db: Database, jobs: list[tuple[str, str, str]], refresh_days: float) -> list[tuple[str, str, str]]:
    cutoff = datetime.now(timezone.utc) - timedelta(days=refresh_days)
    async with db.session() as s:
        recent = {(r.strategy, r.symbol, r.timeframe) for r in (await s.execute(
            select(ResearchExperiment).where(ResearchExperiment.created_at >= cutoff))).scalars()}
    return [j for j in jobs if j not in recent]


async def run_forever(settings, db: Database) -> None:
    """24/7 loop: refresh data -> run due experiments -> studies -> report -> sleep."""
    from research import ml_study, orderbook, report, small_capital
    root = settings.data_dir
    symbols = [x.strip() for x in settings.research_symbols.split(",") if x.strip()]
    tfs = [x.strip() for x in settings.research_timeframes.split(",") if x.strip()]
    await set_status(db, state="starting", pid=os.getpid())
    while True:
        try:
            await set_status(db, state="downloading")
            dl = Downloader(root)
            try:
                for tf in tfs:
                    for sym in symbols:
                        await dl.update(sym, tf)
                        await set_status(db, current=f"data {sym} {tf}")
            finally:
                await dl.close()
            jobs = await due_jobs(db, plan(symbols, tfs), settings.research_refresh_days)
            if jobs:
                await run_batch(db, root, jobs, settings.research_trials, settings.research_workers)
            last_ml = (await db.kv_get(STATUS_KEY, {}) or {}).get("last_ml_study")
            if not last_ml or datetime.fromisoformat(last_ml) < datetime.now(timezone.utc) - timedelta(days=settings.research_refresh_days):
                await set_status(db, state="ml_study")
                res = await asyncio.to_thread(ml_study.run_all, root, symbols[:3], ["15m", "1h", "4h"])
                await db.kv_set("research_ml_study", res)
                await set_status(db, last_ml_study=datetime.now(timezone.utc).isoformat())
            await db.kv_set("research_orderbook_study", await orderbook.study(db))
            await db.kv_set("research_small_capital", await small_capital.study(symbols))
            path = await report.write(db, root)
            await set_status(db, state="sleeping", last_report=str(path))
        except Exception as e:
            log.exception("research cycle failed")
            await set_status(db, state="error", error=repr(e)[:300])
        await asyncio.sleep(3600)


if __name__ == "__main__":
    # one-off batch: python -m research.runner [symbols] [timeframes] [strategies] [trials] [workers]
    import sys

    from core.config import get_settings
    from core.logging import setup_logging
    setup_logging()
    a = sys.argv[1:] + [""] * 5
    s = get_settings()

    async def main():
        db = Database(s.database_url)
        await db.create_all()
        jobs = plan(a[0].split(",") if a[0] else s.research_symbols.split(","),
                    a[1].split(",") if a[1] else s.research_timeframes.split(","),
                    a[2].split(",") if a[2] else None)
        t = time.time()
        await run_batch(db, s.data_dir, jobs, int(a[3] or s.research_trials), int(a[4] or s.research_workers))
        print(json.dumps(await summary(db), indent=1), f"{time.time() - t:.0f}s")
        await db.close()

    asyncio.run(main())
