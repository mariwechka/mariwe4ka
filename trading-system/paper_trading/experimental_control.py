"""Persistent controls shared by the experimental worker, API and Telegram."""
from __future__ import annotations

import asyncio
import csv
import json
import uuid
from functools import lru_cache
from hashlib import sha256
from pathlib import Path

from sqlalchemy import func, select, text

from backend import state as trading_state
from database.models import KV, VirtualAccount, VirtualEvent, VirtualTrade
from research.challenge import HORIZONS, MAIN_DAYS, START, TARGET
from research.strategies import SPECS
from research.virtual import config_hash, now_ms
from risk_management.engine import RiskLimits, RiskState

KIND = "experimental"
STATUS_KEY = "experimental_status"
ACTIVE = ("running", "paused", "stopping")
CANDIDATE_IDS = (162, 90, 12, 184)
ARCHIVE = Path(__file__).resolve().parents[1] / "docs" / "research" / "experiments_2026-12-10_stage19.csv"
ALWAYS_VIRTUAL = "Experimental Paper Trading"
UNIVERSE = {"strategy": "trend_following", "tf": "15m", "market": "spot", "symbol": None,
            "params": {"fast": 20, "slow_mult": 3, "adx_min": 20, "stop_atr": 2, "tp_atr": 4, "side": "long"}}
_write_lock = asyncio.Lock()


@lru_cache
def strategy_version() -> str:
    from research import strategies
    return sha256(Path(strategies.__file__).read_bytes()).hexdigest()


def candidates(archive: Path = ARCHIVE) -> tuple[list[dict], str]:
    raw = archive.read_bytes()
    rows = {int(row["id"]): row for row in csv.DictReader(raw.decode("utf-8-sig").splitlines())}
    out = []
    for candidate_id in CANDIDATE_IDS:
        row = rows[candidate_id]
        if row["strategy"] not in SPECS or row["stage"] != "independent":
            raise ValueError(f"archived candidate #{candidate_id} cannot be reproduced")
        out.append({"candidate_id": candidate_id, "strategy": row["strategy"], "symbol": row["symbol"],
                    "tf": row["timeframe"], "market": row["market"], "params": json.loads(row["params"]),
                    "research_status": row["status"], "research_reasons": row["reasons"]})
    return out, sha256(raw).hexdigest()


def command_key(run: int) -> str:
    return f"experimental_control.{run}"


async def latest_run(db) -> int:
    async with db.session() as session:
        return (await session.scalar(select(func.max(VirtualAccount.run)).where(VirtualAccount.kind == KIND))) or 0


async def start_run(db, settings) -> dict:
    frozen, archive_hash = candidates()
    limits = await trading_state.get_limits(db)
    limits = limits.model_copy(update={"max_leverage": 1.0, "max_open_positions": min(1, limits.max_open_positions),
                                      "max_risk_per_trade": min(limits.max_risk_per_trade, settings.hard_max_risk_per_trade)})
    async with _write_lock, db.session() as ses, ses.begin():
        if db.is_pg:
            await ses.execute(text("SELECT pg_advisory_xact_lock(724120)"))
        active = await ses.scalar(select(VirtualAccount.run).where(
            VirtualAccount.kind == KIND, VirtualAccount.status.in_(ACTIVE)).limit(1))
        if active is not None:
            raise ValueError(f"experimental run {active} is still active; stop it before starting another")
        run = 1 + ((await ses.scalar(select(func.max(VirtualAccount.run)).where(VirtualAccount.kind == KIND))) or 0)
        ids = []
        for spec in [*frozen, UNIVERSE]:
            name = f"#{spec['candidate_id']}" if spec.get("candidate_id") else "Liquid spot"
            cfg = {**spec, "mode": ALWAYS_VIRTUAL, "start": START, "target": TARGET, "main_days": MAIN_DAYS,
                   "horizons": HORIZONS, "limits": limits.model_dump(), "no_top_ups": True, "archive_sha256": archive_hash}
            acc = VirtualAccount(kind=KIND, name=f"{name} · run {run}", profile=name, run=run,
                                 config=cfg, config_hash=config_hash(cfg), version=strategy_version(), cash=START,
                                 start_balance=START, position={}, state={"risk": RiskState().to_dict(), "bars": {},
                                 "checkpoints": {}}, stats={"equity": START})
            # Archived IDs are labels, never foreign keys/aliases for local research rows.
            ses.add(acc)
            await ses.flush()
            ids.append(acc.id)
            ses.add(VirtualEvent(account_id=acc.id, ts=now_ms(), kind="start",
                                 detail={"mode": ALWAYS_VIRTUAL, "config_hash": acc.config_hash}))
    return {"run": run, "account_ids": ids, "unavailable": {"216": "original ensemble members were not archived"}}


async def request_control(db, run: int, action: str) -> dict:
    if action not in {"pause", "resume", "stop", "emergency"}:
        raise ValueError("unknown experimental control")
    async with _write_lock, db.session() as ses, ses.begin():
        if db.is_pg:
            await ses.execute(text("SELECT pg_advisory_xact_lock(724120)"))
        active = await ses.scalar(select(VirtualAccount.id).where(
            VirtualAccount.kind == KIND, VirtualAccount.run == run, VirtualAccount.status.in_(ACTIVE)).limit(1))
        if active is None:
            raise ValueError(f"experimental run {run} is inactive")
        key = command_key(run)
        previous = await ses.get(KV, key)
        if previous and previous.value.get("action") in ("stop", "emergency") and action in ("pause", "resume"):
            raise ValueError("a stopped experimental run cannot be resumed")
        payload = {"run": run, "action": action, "id": uuid.uuid4().hex, "ts": now_ms()}
        if previous:
            previous.value = payload
        else:
            ses.add(KV(key=key, value=payload))
    return payload


async def overview(db) -> dict:
    async with db.session() as ses:
        rows = (await ses.scalars(select(VirtualAccount).where(VirtualAccount.kind == KIND)
                                  .order_by(VirtualAccount.run.desc(), VirtualAccount.id))).all()
    return {"mode": ALWAYS_VIRTUAL, "run": rows[0].run if rows else 0, "target": TARGET,
            "status": await db.kv_get(STATUS_KEY, {}),
            "accounts": [{"id": a.id, "run": a.run, "name": a.name, "status": a.status, "cash": a.cash,
                          "position": a.position, "start_balance": a.start_balance, "config": a.config,
                          "stats": a.stats, "started_at": a.started_at.isoformat()} for a in rows],
            "unavailable": {"216": "original ensemble members were not archived"}}


async def report(db, run: int) -> dict:
    from paper_trading.activity import report_prefix
    from paper_trading.incidents import trade_results

    data = await overview(db)
    data["accounts"] = [account for account in data["accounts"] if account["run"] == run]
    data["run"] = run
    data["daily"] = sorted((await db.kv_prefix(report_prefix(run))).values(), key=lambda day: day["day"])
    ids = [a["id"] for a in data["accounts"]]
    async with db.session() as ses:
        trades = (await ses.scalars(select(VirtualTrade).where(VirtualTrade.account_id.in_(ids))
                                    .order_by(VirtualTrade.id))).all()
    data["trades"] = [{"id": t.id, "account_id": t.account_id, "symbol": t.symbol, "entry_ts": t.entry_ts,
                       "exit_ts": t.exit_ts, "pnl": t.pnl, "fees": t.fees, "slippage": t.slippage_cost,
                       "open_reason": t.reason_open, "close_reason": t.reason_close, "detail": t.detail} for t in trades]
    data["incident_comparison"] = trade_results(trades)
    return data
