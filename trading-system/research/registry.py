"""Hypothesis registry: the autonomous agent's work queue.

Each hypothesis = (strategy family, market, timeframe, data version). Its SHA-256 hash is the primary
key, so the same experiment is never run twice: a configuration is re-run only when a new data quarter
exists (new, unseen bars), never because an earlier run failed. Every run still adds its trials to the
global count that deflates every Sharpe ratio, so re-running cannot manufacture a pass.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone

import pandas as pd
from sqlalchemy import select

from database.models import ResearchExperiment, ResearchHypothesis
from research.data import load
from research.strategies import NEEDS_REF, SPECS, STAGE19

PROTOCOL = "stage18-protocol"   # acceptance criteria in research/engine.py; the agent cannot change them
TF_WEIGHT = {"4h": 3.0, "1h": 3.0, "30m": 3.0, "15m": 2.0, "5m": 1.0, "3m": 0.5, "1m": 0.5}


def data_version(root: str, symbol: str, tf: str) -> str:
    df = load(root, symbol, tf)
    if df.empty:
        return "none"
    t = pd.to_datetime(int(df["ts"].iat[-1]), unit="ms", utc=True)
    return f"{t.year}Q{(t.month - 1) // 3 + 1}"


def hyp_hash(spec: dict) -> str:
    return hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()


def priority(name: str, tf: str, reached: dict[str, int]) -> float:
    # untested families first; then families that got furthest; slower timeframes (lower costs) first
    return (10.0 if name in STAGE19 else 0.0) + TF_WEIGHT.get(tf, 1.0) + min(reached.get(name, 0), 10) * 0.2


async def sync(db, root: str, symbols: list[str], tfs: list[str]) -> int:
    """Add every missing (family, market, tf, data version); mark ones already covered by an experiment."""
    async with db.session() as s:
        have = {h for (h,) in (await s.execute(select(ResearchHypothesis.hash))).all()}
        exps = (await s.execute(select(ResearchExperiment.strategy, ResearchExperiment.symbol, ResearchExperiment.timeframe,
                                       ResearchExperiment.created_at, ResearchExperiment.id, ResearchExperiment.stage))).all()
    reached: dict[str, int] = {}
    done: dict[tuple, int] = {}
    for st, sym, tf, created, eid, stage in exps:
        reached[st] = reached.get(st, 0) + (stage == "independent")
        q = f"{created.year}Q{(created.month - 1) // 3 + 1}"
        done[(st, sym, tf, q)] = eid
    new = []
    for tf in tfs:
        for sym in symbols:
            dv = data_version(root, sym, tf)
            if dv == "none":
                continue
            for name in SPECS:
                spec = {"strategy": name, "symbol": sym, "tf": tf, "market": "swap", "data": dv, "protocol": PROTOCOL}
                h = hyp_hash(spec)
                if h in have:
                    continue
                skip = name in NEEDS_REF and sym == "BTC/USDT"
                ref = done.get((name, sym, tf, dv))
                new.append(ResearchHypothesis(hash=h, kind="strategy", name=name, spec=spec, priority=priority(name, tf, reached),
                                              status="skipped" if skip else ("done" if ref else "queued"),
                                              result_ref=str(ref or ""), note="reference market itself" if skip else
                                              ("covered by an earlier experiment" if ref else "")))
    if new:
        async with db.session() as s, s.begin():
            s.add_all(new)
    return len(new)


async def next_batch(db, limit: int) -> list[ResearchHypothesis]:
    async with db.session() as s:
        return list((await s.execute(select(ResearchHypothesis).where(ResearchHypothesis.status == "queued")
                                     .order_by(ResearchHypothesis.priority.desc(), ResearchHypothesis.created_at)
                                     .limit(limit))).scalars())


async def mark(db, hashes: list[str], status: str, refs: dict[str, str] | None = None) -> None:
    async with db.session() as s, s.begin():
        for h in hashes:
            row = await s.get(ResearchHypothesis, h)
            row.status, row.attempts, row.last_run = status, row.attempts + 1, datetime.now(timezone.utc)
            row.result_ref = (refs or {}).get(h, row.result_ref)


async def counts(db) -> dict:
    async with db.session() as s:
        rows = (await s.execute(select(ResearchHypothesis.name, ResearchHypothesis.status))).all()
    out: dict = {}
    for name, st in rows:
        out.setdefault(name, {}).setdefault(st, 0)
        out[name][st] += 1
    return out
